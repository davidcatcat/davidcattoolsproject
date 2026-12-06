"""#3347: a route refusal's fixed snapshot facts are kept in developer.error_cause.

The refusals here are real RouteErrors raised by the real run_route (only the
Git read underneath is made to fail), and the cause is written and read back
through the real TaskStore. No test data here is credential-shaped.
"""

from argparse import Namespace
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import opencode_direct_developer
from llmtool import task_store as task_store_module
from llmtool import task_submission_cli as submission_cli
from llmtool.developer_routes import ClaudeRoute, RouteError, base as route_base
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id
from llmtool.task_submission_cli import (_attach_snapshot_failure_cause,
                                         _snapshot_failure_cause, run_task_record_pm)

import review_trust_fixture
import worker_policy_fixture
from test_prespawn_snapshot_3325 import SOURCE, _Boundary, _NamedRoute

# A value that must never reach a record: it stands for a path or Git output.
LEAK = '/private/fixture/worktree/out.txt'

ROUTES = ('claude', 'agy', 'opencode', 'gw_agent')

VALID_FACTS = {
    'snapshot_step': 'refs',
    'inner_code': 'GIT_INSPECTION_FAILED',
    'git_subcommand': 'for-each-ref',
    'git_exit_status': 1,
}
FULL = 'REFS__GIT_INSPECTION_FAILED__FOR_EACH_REF__X1'


def setUpModule():
    review_trust_fixture.start_module()
    worker_policy_fixture.start_module()


def tearDownModule():
    worker_policy_fixture.stop_module()
    review_trust_fixture.stop_module()


def _refusal(facts, code='CLAUDE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT'):
    try:
        raise RouteError(code, facts=facts)
    except RouteError as exc:
        return exc


def _git_error(*, subcommand, step=None):
    """The fixed-code error task_completion._git raises for a failed Git run."""
    error = LLMToolError('Git read failed at ' + LEAK)
    error.completion_code = 'GIT_INSPECTION_FAILED'
    error.git_started = True
    error.git_subcommand = subcommand
    error.git_exit_status = 128
    if step is not None:
        error.snapshot_step = step
    return error


class SnapshotCauseTableTests(unittest.TestCase):
    """One row per fact: present, absent and malformed."""

    ROWS = (
        # (fact, value or ABSENT, expected cause)
        ('snapshot_step', 'refs', FULL),
        ('snapshot_step', None, None),
        ('snapshot_step', 'Refs', None),
        ('snapshot_step', LEAK, None),
        ('snapshot_step', 'refs step', None),
        ('snapshot_step', 7, None),
        ('snapshot_step', 'r' * 65, None),
        ('inner_code', 'GIT_INSPECTION_FAILED', FULL),
        ('inner_code', None, None),
        ('inner_code', 'git inspection failed', None),
        ('inner_code', 'FAILED: ' + LEAK, None),
        ('inner_code', b'GIT_INSPECTION_FAILED', None),
        ('inner_code', 'C' * 65, None),
        ('git_subcommand', 'for-each-ref', FULL),
        ('git_subcommand', None, 'REFS__GIT_INSPECTION_FAILED__X1'),
        ('git_subcommand', 'for-each-ref --format', 'REFS__GIT_INSPECTION_FAILED__X1'),
        ('git_subcommand', 'Rev-Parse', 'REFS__GIT_INSPECTION_FAILED__X1'),
        ('git_subcommand', LEAK, 'REFS__GIT_INSPECTION_FAILED__X1'),
        ('git_subcommand', 'g' * 33, 'REFS__GIT_INSPECTION_FAILED__X1'),
        ('git_subcommand', 5, 'REFS__GIT_INSPECTION_FAILED__X1'),
        ('git_exit_status', 1, FULL),
        ('git_exit_status', -9, 'REFS__GIT_INSPECTION_FAILED__FOR_EACH_REF__XN9'),
        ('git_exit_status', None, 'REFS__GIT_INSPECTION_FAILED__FOR_EACH_REF'),
        ('git_exit_status', '1', 'REFS__GIT_INSPECTION_FAILED__FOR_EACH_REF'),
        ('git_exit_status', True, 'REFS__GIT_INSPECTION_FAILED__FOR_EACH_REF'),
        ('git_exit_status', 1.0, 'REFS__GIT_INSPECTION_FAILED__FOR_EACH_REF'),
    )

    def test_each_fact_present_absent_and_malformed(self):
        for fact, value, expected in self.ROWS:
            with self.subTest(fact=fact, value=value):
                facts = dict(VALID_FACTS)
                if value is None:
                    del facts[fact]
                else:
                    facts[fact] = value
                cause = _snapshot_failure_cause(_refusal(facts))
                self.assertEqual(cause, expected)
                if cause is not None:
                    self.assertIsNotNone(task_store_module._ERROR_CAUSE.fullmatch(cause))
                    self.assertNotIn('PRIVATE', cause)
                    self.assertNotIn('OUT_TXT', cause)

    def test_other_facts_never_reach_the_cause(self):
        facts = dict(VALID_FACTS, git_state_label='PRE_SPAWN_SNAPSHOT', path=LEAK,
                     message='fatal: ' + LEAK, changed_files=(LEAK,), head=SOURCE)
        self.assertEqual(_snapshot_failure_cause(_refusal(facts)), FULL)

    def test_only_a_route_refusal_with_facts_gives_a_cause(self):
        other = LLMToolError('not a route refusal')
        other.facts = dict(VALID_FACTS)
        self.assertIsNone(_snapshot_failure_cause(other))
        self.assertIsNone(_snapshot_failure_cause(RuntimeError(LEAK)))
        self.assertIsNone(_snapshot_failure_cause(None))
        self.assertIsNone(_snapshot_failure_cause(_refusal(None)))
        self.assertIsNone(_snapshot_failure_cause(_refusal({'git_state_label': 'SNAPSHOT'})))


class SnapshotCauseLengthTests(unittest.TestCase):
    def test_longest_closed_form_values_keep_step_and_inner_code(self):
        step = 'a' + 'b' * 63            # _FIXED_STEP_RE allows 64 characters
        inner = 'C' * 64                 # _FIXED_CODE_RE allows 64 characters
        subcommand = 'd' + 'e' * 31      # _GIT_SUBCOMMAND_RE allows 32 characters
        for status in (10 ** 18 - 1, -(10 ** 18 - 1), 10 ** 40, 128):
            with self.subTest(status=status):
                cause = _snapshot_failure_cause(_refusal({
                    'snapshot_step': step, 'inner_code': inner,
                    'git_subcommand': subcommand, 'git_exit_status': status}))
                digest = hashlib.sha256(
                    (step + '\0' + inner).encode('ascii')).hexdigest()[:8].upper()
                self.assertIsNotNone(task_store_module._ERROR_CAUSE.fullmatch(cause))
                self.assertEqual(len(cause), 64)
                self.assertEqual(cause, step.upper()[:26] + '__' + inner[:25] + '__H' + digest)

    def test_optional_facts_are_left_out_exit_status_first(self):
        step, inner = 'git_snapshot_common_dir', 'GIT_INSPECTION_FAILED'
        base = 'GIT_SNAPSHOT_COMMON_DIR__GIT_INSPECTION_FAILED'
        cases = (
            ('rev-parse', 128, base + '__REV_PARSE__X128'),
            ('rev-parse', 10 ** 18 - 1, base + '__REV_PARSE'),
            ('d' + 'e' * 31, 128, base + '__X128'),
            ('d' + 'e' * 31, 10 ** 18 - 1, base),
        )
        for subcommand, status, expected in cases:
            with self.subTest(subcommand=subcommand, status=status):
                cause = _snapshot_failure_cause(_refusal({
                    'snapshot_step': step, 'inner_code': inner,
                    'git_subcommand': subcommand, 'git_exit_status': status}))
                self.assertEqual(cause, expected)
                self.assertLessEqual(len(cause), 64)

    def test_step_and_inner_code_that_just_fit_are_kept_whole(self):
        step, inner = 's' * 40, 'I' * 22   # 40 + 2 + 22 = 64
        cause = _snapshot_failure_cause(_refusal({
            'snapshot_step': step, 'inner_code': inner,
            'git_subcommand': 'status', 'git_exit_status': 1}))
        self.assertEqual(cause, 'S' * 40 + '__' + inner)


class RouteRefusalCauseTests(unittest.TestCase):
    """Each route's real run_route refusal, before the run and after it."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def _request(self):
        return {
            'root': str(self.root), 'model': 'claude-test-1', 'effort': 'low',
            'expected_branch': 'task-branch', 'expected_head': SOURCE,
            'write_paths': ['src.py'], 'executable': '/usr/bin/true',
            'prompt': 'Plain task text.',
        }

    def _run(self, route, *, collect, status_paths, runner):
        with patch.object(route_base, 'resolve_route_timeout', return_value=60), \
                patch.object(route_base.task_completion, 'collect_git_snapshot',
                             side_effect=collect), \
                patch.object(route_base, '_git_status_paths', side_effect=status_paths):
            with self.assertRaises(RouteError) as caught:
                route_base.run_route(route, self._request(), gate=lambda: True,
                                     runner=runner, boundary=_Boundary(),
                                     snapshot=lambda _root: {'files': {}})
        return caught.exception

    @staticmethod
    def _git(branch='task-branch'):
        return SimpleNamespace(branch=branch, head=SOURCE, clean=True)

    @staticmethod
    def _no_runner(*_args, **_kwargs):
        raise AssertionError('the provider process must not start')

    def _assert_writers_keep(self, exc, expected_code, expected_cause):
        self.assertEqual(exc.code, expected_code)
        # Claude, AGY and OpenCode writers: the record gains the cause only.
        developer = {'state': 'BLOCKED', 'error_code': exc.code, 'execution': None}
        before = copy.deepcopy(developer)
        _attach_snapshot_failure_cause(developer, exc)
        self.assertEqual(developer, dict(before, error_cause=expected_cause))
        self.assertEqual(developer['error_code'], expected_code)
        # gw-agent's persist_failure receives the same cause.
        self.assertEqual(_snapshot_failure_cause(exc), expected_cause)
        self.assertNotIn('PRIVATE', expected_cause)

    def test_binding_snapshot_refusal_before_the_run_for_each_route(self):
        def collect(_root):
            raise _git_error(subcommand='rev-parse', step='git_snapshot_head')

        for name in ROUTES:
            with self.subTest(route=name):
                exc = self._run(_NamedRoute(name), collect=collect,
                                status_paths=lambda _root: (), runner=self._no_runner)
                self._assert_writers_keep(
                    exc, name.upper() + '_D6_BINDING_INVALID',
                    'GIT_SNAPSHOT_HEAD__GIT_INSPECTION_FAILED__REV_PARSE__X128')

    def test_status_refusal_before_the_run_for_each_route(self):
        def status_paths(_root):
            raise _git_error(subcommand='status')

        for name in ROUTES:
            with self.subTest(route=name):
                exc = self._run(_NamedRoute(name), collect=lambda _root: self._git(),
                                status_paths=status_paths, runner=self._no_runner)
                self._assert_writers_keep(
                    exc, name.upper() + '_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT',
                    'STATUS__GIT_INSPECTION_FAILED__STATUS__X128')

    def test_status_refusal_after_the_run(self):
        calls = {'count': 0}

        def status_paths(_root):
            calls['count'] += 1
            if calls['count'] == 1:
                return ()
            raise _git_error(subcommand='status')

        exc = self._run(ClaudeRoute({'executable': '/usr/bin/true'}),
                        collect=lambda _root: self._git(), status_paths=status_paths,
                        runner=lambda *_args, **_kwargs: (0, b'', b''))
        self._assert_writers_keep(exc, 'CLAUDE_GIT_STATE_CHANGED_SNAPSHOT',
                                  'STATUS__GIT_INSPECTION_FAILED__STATUS__X128')

    def test_refusal_without_snapshot_facts_leaves_the_record_as_main_writes_it(self):
        for name in ROUTES:
            with self.subTest(route=name):
                exc = self._run(_NamedRoute(name),
                                collect=lambda _root: self._git(branch='other-branch'),
                                status_paths=lambda _root: (), runner=self._no_runner)
                self.assertEqual(exc.code, name.upper() + '_D6_BINDING_INVALID')
                developer = {'state': 'BLOCKED', 'error_code': exc.code, 'execution': None}
                before = copy.deepcopy(developer)
                _attach_snapshot_failure_cause(developer, exc)
                self.assertEqual(developer, before)
                self.assertIsNone(_snapshot_failure_cause(exc))

    def test_a_cause_already_on_the_record_is_never_replaced(self):
        exc = _refusal(dict(VALID_FACTS))
        for existing in ('TASK_STORE_BUSY', 'UNCLASSIFIED', 'GW_AGENT_USAGE_PARTIAL'):
            with self.subTest(existing=existing):
                developer = {'state': 'BLOCKED', 'error_code': exc.code,
                             'error_cause': existing}
                _attach_snapshot_failure_cause(developer, exc)
                self.assertEqual(developer['error_cause'], existing)


class SnapshotCauseStoreTests(unittest.TestCase):
    """The cause is accepted by the real TaskStore check and reads back as written."""

    def setUp(self):
        patcher = patch.object(submission_cli.worker_dispatch,
                               'authorize_task_store_change', return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')

    def _running_opencode_task(self, executor_task_id='executor-one'):
        # A failed record keeps holding its D6 (cleanup is UNKNOWN), so each
        # Task in one store needs its own D6 name.
        response = json.dumps({
            'schema_version': 1, 'summary': 'Bounded snapshot cause test.',
            'developer_assignment': {
                'route': 'opencode', 'risk': 'LOW', 'goal': 'Record a failed start.',
                'acceptance': ['The failure is persisted once.'],
            },
        })
        task = run_task_record_pm(
            Namespace(stdin_json=True), store=self.store,
            input_stream=io.StringIO(json.dumps({
                'request': 'Record a failed OpenCode start.', 'response': response,
            })), return_record=True)
        task_id = task['task_id']
        developer = {
            'assignment_id': new_id(), 'selection_source': 'PM',
            'executor_task_id': executor_task_id, 'state': 'DEVELOPER_PENDING',
            'provider_profile': 'opencode', 'provider_type': None, 'model': None,
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-' + new_id(), 'source_sha': SOURCE,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED', 'read_paths': ['src.py'],
            'write_paths': ['src.py'], 'acceptance': ['The failure is persisted once.'],
            'context_sha256': 'b' * 64, 'egress_basis': 'Approved test fixture.',
            'input_bytes': 1, 'max_tokens': None, 'artifact_format': 'unified_diff',
            'artifact': None, 'artifact_sha256': None, 'usage': None, 'error_code': None,
            'execution': None, 'created_at': '2026-12-07T00:00:00Z',
        }
        self.store.compare_and_update(task_id, expected={'developer': None},
                                      developer=developer)
        developer.update(state='DEVELOPER_DISPATCHING', provider_type='opencode-cli',
                         model='opencode/test-free',
                         max_tokens=opencode_direct_developer.MAX_OUTPUT_TOKENS)
        self.store.update(task_id, developer=developer)
        self.store.record_opencode_launch(task_id, assignment_id=developer['assignment_id'],
                                          pid=321, start_time='123456', pgid=321)
        return task_id

    def _failed(self, current, exc):
        # The record the OpenCode adapter-failure writer builds for a refusal.
        failed = dict(current, state='DEVELOPER_OUTCOME_UNKNOWN',
                      error_code='OPENCODE_ADAPTER_UNKNOWN',
                      execution={
                          'status': 'UNKNOWN', 'native_session_id': None,
                          'process_exit_code': None, 'stdout_sha256': None,
                          'elapsed_ms': None, 'cleanup_status': 'UNKNOWN',
                          'usage_source': 'UNKNOWN', 'source_bytes': None,
                          'source_file_count': None, 'source_manifest_sha256': None,
                      })
        _attach_snapshot_failure_cause(failed, exc)
        return failed

    def test_real_store_accepts_and_returns_the_snapshot_cause(self):
        step, inner = 'a' + 'b' * 63, 'C' * 64
        for executor, facts, expected in (
                ('executor-one', dict(VALID_FACTS), FULL),
                ('executor-two', {'snapshot_step': step, 'inner_code': inner,
                                  'git_subcommand': 'd' + 'e' * 31,
                                  'git_exit_status': 10 ** 40}, None)):
            with self.subTest(expected=expected):
                task_id = self._running_opencode_task(executor)
                current = self.store.get(task_id)['developer']
                exc = _refusal(facts, code='OPENCODE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT')
                failed = self._failed(current, exc)
                self.assertIn('error_cause', failed)
                if expected is not None:
                    self.assertEqual(failed['error_cause'], expected)
                saved = self.store.compare_and_update(
                    task_id, expected={'developer': current}, developer=failed)
                self.assertEqual(saved['developer'], failed)
                stored = self.store.get(task_id)['developer']
                self.assertEqual(stored['error_cause'], failed['error_cause'])
                self.assertEqual(stored['error_code'], 'OPENCODE_ADAPTER_UNKNOWN')

    def test_real_store_record_without_snapshot_facts_has_no_cause(self):
        task_id = self._running_opencode_task()
        current = self.store.get(task_id)['developer']
        failed = self._failed(current, _refusal({}, code='OPENCODE_D6_BINDING_INVALID'))
        self.assertNotIn('error_cause', failed)
        self.store.compare_and_update(task_id, expected={'developer': current},
                                      developer=failed)
        self.assertNotIn('error_cause', self.store.get(task_id)['developer'])


if __name__ == '__main__':
    unittest.main()
