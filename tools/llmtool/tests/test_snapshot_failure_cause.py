"""#3347: a route refusal's fixed snapshot facts are kept in developer.error_cause.

The refusals here are real RouteErrors raised by the real run_route (only the
Git read underneath is made to fail). They are written through each route's
real failure writer, the one its delegate calls: Claude, AGY, OpenCode and
gw-agent. The OpenCode writer and the whole OpenCode delegate also write
through the real TaskStore and are read back. No test data here is
credential-shaped.
"""

from argparse import Namespace
import copy
from contextlib import redirect_stdout
import hashlib
import inspect
import io
import json
import os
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
from llmtool.task_submission_cli import _snapshot_failure_cause, run_task_record_pm

import review_trust_fixture
import test_task_submission_cli as cli_fixture
import worker_policy_fixture
from test_prespawn_snapshot_3325 import SOURCE, _Boundary, _NamedRoute

# A value that must never reach a record: it stands for a path or Git output.
LEAK = '/private/fixture/worktree/out.txt'

VALID_FACTS = {
    'snapshot_step': 'refs',
    'inner_code': 'GIT_INSPECTION_FAILED',
    'git_subcommand': 'for-each-ref',
    'git_exit_status': 1,
}
FULL = 'REFS__GIT_INSPECTION_FAILED__FOR_EACH_REF__X1'
BINDING_CAUSE = 'GIT_SNAPSHOT_HEAD__GIT_INSPECTION_FAILED__REV_PARSE__X128'
STATUS_CAUSE = 'STATUS__GIT_INSPECTION_FAILED__STATUS__X128'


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


def _git(branch='task-branch'):
    return SimpleNamespace(branch=branch, head=SOURCE, clean=True)


def _no_runner(*_args, **_kwargs):
    raise AssertionError('the provider process must not start')


def _run_route_refusal(route, *, collect, status_paths, runner=_no_runner):
    """The RouteError the real run_route raises when only its Git read fails."""
    with tempfile.TemporaryDirectory() as temp:
        request = {
            'root': str(Path(temp).resolve()), 'model': 'claude-test-1', 'effort': 'low',
            'expected_branch': 'task-branch', 'expected_head': SOURCE,
            'write_paths': ['src.py'], 'executable': '/usr/bin/true',
            'prompt': 'Plain task text.',
        }
        with patch.object(route_base, 'resolve_route_timeout', return_value=60), \
                patch.object(route_base.task_completion, 'collect_git_snapshot',
                             side_effect=collect), \
                patch.object(route_base, '_git_status_paths', side_effect=status_paths):
            try:
                route_base.run_route(route, request, gate=lambda: True, runner=runner,
                                     boundary=_Boundary(),
                                     snapshot=lambda _root: {'files': {}})
            except RouteError as exc:
                return exc
    raise AssertionError('run_route did not refuse')


def binding_refusal(name):
    """Pre-run refusal: the Git snapshot of the D6 binding raises."""
    def collect(_root):
        raise _git_error(subcommand='rev-parse', step='git_snapshot_head')
    return _run_route_refusal(_NamedRoute(name), collect=collect,
                              status_paths=lambda _root: ())


def status_refusal(name):
    """Pre-run refusal: reading Git status raises."""
    def status_paths(_root):
        raise _git_error(subcommand='status')
    return _run_route_refusal(_NamedRoute(name), collect=lambda _root: _git(),
                              status_paths=status_paths)


def plain_binding_refusal(name):
    """Pre-run refusal with the same code but no snapshot facts (wrong branch)."""
    return _run_route_refusal(_NamedRoute(name),
                              collect=lambda _root: _git(branch='other-branch'),
                              status_paths=lambda _root: ())


def post_run_status_refusal(route):
    """Post-run refusal of the real Claude route: Git status raises after the run."""
    calls = {'count': 0}

    def status_paths(_root):
        calls['count'] += 1
        if calls['count'] == 1:
            return ()
        raise _git_error(subcommand='status')

    return _run_route_refusal(route, collect=lambda _root: _git(),
                              status_paths=status_paths,
                              runner=lambda *_args, **_kwargs: (0, b'', b''))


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
        for status in (10 ** 57 - 1, -(10 ** 57 - 1), 10 ** 18, 10 ** 40, 10 ** 5000, 128):
            with self.subTest(status_digits=len(str(abs(status))) if status < 10 ** 60 else 'huge'):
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

    def test_any_exit_status_the_route_accepts_is_kept_when_it_fits(self):
        # Review F2: the route keeps any non-bool int; the cause keeps it
        # whenever its encoded form fits the 64-character field.
        nines = 10 ** 57 - 1
        cases = (
            (10 ** 18, 'A__B__X1' + '0' * 18),
            (-(10 ** 18), 'A__B__XN1' + '0' * 18),
            (nines, 'A__B__X' + '9' * 57),                      # exactly 64
            (-(10 ** 56 - 1), 'A__B__XN' + '9' * 56),           # exactly 64
            (-nines, 'A__B'),                                   # 65: left out
            (10 ** 57, 'A__B'),                                 # never fits
            (10 ** 5000, 'A__B'),                               # never converted
            (-(10 ** 5000), 'A__B'),
        )
        for status, expected in cases:
            with self.subTest(expected=expected):
                cause = _snapshot_failure_cause(_refusal({
                    'snapshot_step': 'a', 'inner_code': 'B', 'git_exit_status': status}))
                self.assertEqual(cause, expected)
                self.assertLessEqual(len(cause), 64)
                self.assertIsNotNone(task_store_module._ERROR_CAUSE.fullmatch(cause))


class RouteRefusalFactsTests(unittest.TestCase):
    """The real run_route refusals used below carry the facts this Task keeps."""

    def test_each_route_refusal_carries_its_snapshot_facts(self):
        for name in ('claude', 'agy', 'opencode', 'gw_agent'):
            with self.subTest(route=name):
                binding = binding_refusal(name)
                self.assertEqual(binding.code, name.upper() + '_D6_BINDING_INVALID')
                self.assertEqual(_snapshot_failure_cause(binding), BINDING_CAUSE)
                status = status_refusal(name)
                self.assertEqual(status.code,
                                 name.upper() + '_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT')
                self.assertEqual(_snapshot_failure_cause(status), STATUS_CAUSE)
                plain = plain_binding_refusal(name)
                self.assertEqual(plain.code, binding.code)
                self.assertIsNone(_snapshot_failure_cause(plain))


def _record_pm_task(store):
    """A real PM-responded Task record from the real TaskStore."""
    response = json.dumps({
        'schema_version': 1, 'summary': 'Bounded snapshot cause test.',
        'developer_assignment': {
            'route': 'opencode', 'risk': 'LOW', 'goal': 'Record a failed start.',
            'acceptance': ['The failure is persisted once.'],
        },
    })
    return run_task_record_pm(
        Namespace(stdin_json=True), store=store,
        input_stream=io.StringIO(json.dumps({
            'request': 'Record a failed Developer start.', 'response': response,
        })), return_record=True)


def _dispatching(profile, provider_type, model, *, executor_task_id='executor-one'):
    return {
        'assignment_id': new_id(), 'selection_source': 'PM',
        'executor_task_id': executor_task_id, 'state': 'DEVELOPER_DISPATCHING',
        'provider_profile': profile, 'provider_type': provider_type, 'model': model,
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'session_id': 'dev-' + new_id(), 'source_sha': SOURCE,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED', 'read_paths': ['src.py'],
        'write_paths': ['src.py'], 'acceptance': ['The failure is persisted once.'],
        'context_sha256': 'b' * 64, 'egress_basis': 'Approved test fixture.',
        'input_bytes': 1, 'max_tokens': None, 'artifact_format': 'unified_diff',
        'artifact': None, 'artifact_sha256': None, 'usage': None, 'error_code': None,
        'execution': None, 'created_at': '2026-12-07T00:00:00Z',
    }


class _RecordingStore:
    """Holds one real Task record in memory and records each write.

    It stands in for persistence only; the failure writers under test run
    unchanged. The real TaskStore round trip is in SnapshotCauseStoreTests
    and OpenCodeDelegateRefusalTests.
    """

    def __init__(self, record):
        self.record = copy.deepcopy(record)
        self.writes = []

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise KeyError(task_id)
        return copy.deepcopy(self.record)

    def update(self, task_id, **changes):
        self.get(task_id)
        self.writes.append(copy.deepcopy(changes))
        self.record.update(copy.deepcopy(changes))
        return self.get(task_id)

    def compare_and_update(self, task_id, *, expected, **changes):
        current = self.get(task_id)
        if any(current.get(key) != value for key, value in expected.items()):
            raise LLMToolError('expected record changed')
        return self.update(task_id, **changes)


class DelegateFailureWriterTests(unittest.TestCase):
    """Each route's real failure writer, fed each route's real refusal."""

    def setUp(self):
        patcher = patch.object(submission_cli.worker_dispatch,
                               'authorize_task_store_change', return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base_record = _record_pm_task(TaskStore(Path(temp.name).resolve() / 'tasks'))
        # The gw-agent writer first files the failure in the availability
        # record; that separate store is not under test here.
        availability = patch.object(submission_cli.worker_availability,
                                    'record_gw_agent_failure')
        self.availability = availability.start()
        self.addCleanup(availability.stop)
        self.templates = {
            'claude': _dispatching('claude', 'claude-cli', 'claude-test-1'),
            'agy': _dispatching('agy', 'agy-cli', 'gemini-test-1'),
            'opencode': _dispatching('opencode', 'opencode-cli', 'opencode/test-free'),
            'gw_agent': _dispatching('gw-agent', 'gw-agent-cli', 'gw-test-1'),
        }

    def _write(self, name, exc, *, changes=None, route=None):
        """Run the route's writer once; return the one developer record it wrote."""
        developer = copy.deepcopy(self.templates[name])
        developer.update(changes or {})
        record = dict(self.base_record, developer=copy.deepcopy(developer))
        store = _RecordingStore(record)
        task_id = record['task_id']
        if name == 'claude':
            # The delegate runs these two writers in this order. Its inline
            # CLAUDE_NO_CHANGES reply branch between them acts only on a
            # returned route result with a parsed CLI result; these refusals
            # come before any result (result=None), so it does nothing here.
            route = route if route is not None else ClaudeRoute(
                {'executable': '/usr/bin/true'})
            self.assertIsNone(getattr(route, 'parsed_cli_result', None))
            submission_cli._claude_route_refusal_record(
                developer, exc, exc.code, model='claude-test-1', result=None,
                owner_gate_denied=False)
            submission_cli._persist_claude_route_refusal(
                store, task_id, developer, exc, exc.code, route=route, result=None,
                owner_gate_denied=False)
        elif name == 'agy':
            submission_cli._persist_agy_route_refusal(
                store, task_id, developer, exc, model='gemini-test-1', result=None,
                owner_gate_denied=False, expected_developer=copy.deepcopy(developer))
        elif name == 'opencode':
            saved = submission_cli._persist_opencode_adapter_failure(
                store, task_id, developer, exc, model='opencode/test-free',
                expected_developer=copy.deepcopy(developer))
            self.assertEqual(saved['developer'], store.record['developer'])
        else:
            with redirect_stdout(io.StringIO()):
                code = submission_cli._persist_gw_agent_route_refusal(
                    store, store.get(task_id), developer, copy.deepcopy(developer), exc,
                    owner_gate_denied=False, route=route)
            self.assertEqual(code, 1)
        self.assertEqual(len(store.writes), 1)
        return store.writes[0]['developer']

    @staticmethod
    def _stored_code(name, exc):
        return {'claude': exc.code, 'agy': exc.code,
                'opencode': 'OPENCODE_ADAPTER_UNKNOWN',
                'gw_agent': 'DEVELOPER_' + exc.code}[name]

    def test_pre_run_snapshot_refusals_keep_their_facts_for_each_route(self):
        for name in self.templates:
            for refuse, expected in ((binding_refusal, BINDING_CAUSE),
                                     (status_refusal, STATUS_CAUSE)):
                with self.subTest(route=name, refusal=refuse.__name__):
                    exc = refuse(name)
                    written = self._write(name, exc)
                    self.assertEqual(written['error_cause'], expected)
                    self.assertEqual(written['error_code'], self._stored_code(name, exc))
                    self.assertNotIn('PRIVATE', json.dumps(written))
                    # Without the facts, the same refusal code writes the same
                    # record, only without error_cause.
                    without = self._write(name, RouteError(exc.code))
                    self.assertNotIn('error_cause', without)
                    self.assertEqual(without, {key: value for key, value in written.items()
                                               if key != 'error_cause'})

    def test_refusal_without_snapshot_facts_writes_the_record_main_writes(self):
        for name in self.templates:
            with self.subTest(route=name):
                plain = plain_binding_refusal(name)
                written = self._write(name, plain)
                self.assertNotIn('error_cause', written)
                self.assertEqual(written['error_code'], self._stored_code(name, plain))
                with_facts = self._write(name, binding_refusal(name))
                self.assertEqual(written, {key: value for key, value in with_facts.items()
                                           if key != 'error_cause'})

    def test_post_run_status_refusal_through_the_claude_writer(self):
        route = ClaudeRoute({'executable': '/usr/bin/true'})
        exc = post_run_status_refusal(route)
        self.assertEqual(exc.code, 'CLAUDE_GIT_STATE_CHANGED_SNAPSHOT')
        written = self._write('claude', exc, route=route)
        self.assertEqual(written['error_cause'], STATUS_CAUSE)
        self.assertEqual(written['error_code'], 'CLAUDE_GIT_STATE_CHANGED_SNAPSHOT')
        self.assertEqual(written['state'], 'BLOCKED')

    def test_a_cause_already_on_the_record_is_never_replaced(self):
        for name in ('claude', 'agy', 'opencode'):
            for existing in ('TASK_STORE_BUSY', 'UNCLASSIFIED'):
                with self.subTest(route=name, existing=existing):
                    written = self._write(name, binding_refusal(name),
                                          changes={'error_cause': existing})
                    self.assertEqual(written['error_cause'], existing)

    def test_gw_agent_partial_usage_mark_still_wins(self):
        # The gw-agent writer marks partial usage counts in error_cause (#1019);
        # a refusal that also carries snapshot facts never replaces that mark.
        exc = RouteError('GW_AGENT_BUDGET_EXCEEDED', facts=dict(
            VALID_FACTS, gateway_usage={'status': 'PARTIAL', 'calls': 3,
                                        'calls_without_usage': 1,
                                        'input_tokens': 10, 'output_tokens': 5}))
        written = self._write('gw_agent', exc)
        self.assertEqual(written['error_cause'], 'GW_AGENT_USAGE_PARTIAL')
        self.assertEqual(written['error_code'], 'DEVELOPER_GW_AGENT_BUDGET_EXCEEDED')
        self.assertEqual(written['usage'], {'prompt_tokens': 10, 'completion_tokens': 5,
                                            'total_tokens': 15})

    def test_gw_agent_writer_files_the_unchanged_error_code(self):
        exc = binding_refusal('gw_agent')
        self._write('gw_agent', exc)
        self.assertEqual(self.availability.call_args.kwargs['error_code'],
                         'DEVELOPER_GW_AGENT_D6_BINDING_INVALID')

    def test_each_delegate_calls_the_writer_tested_here(self):
        for delegate, writers in (
                (submission_cli.run_task_claude_delegate,
                 ('_claude_route_refusal_record(', '_persist_claude_route_refusal(')),
                (submission_cli.run_task_agy_delegate, ('_persist_agy_route_refusal(',)),
                (submission_cli.run_task_opencode_delegate,
                 ('_persist_opencode_adapter_failure(',)),
                (submission_cli.run_task_gw_agent_delegate,
                 ('_persist_gw_agent_route_refusal(', '_persist_gw_agent_failure('))):
            source = inspect.getsource(delegate)
            for writer in writers:
                with self.subTest(delegate=delegate.__name__, writer=writer):
                    self.assertIn(writer, source)

    def test_claude_delegate_keeps_its_no_change_branch_between_the_writers(self):
        # The CLAUDE_NO_CHANGES reply branch stays in the delegate, after the
        # first writer and before the stored write.
        source = inspect.getsource(submission_cli.run_task_claude_delegate)
        first = source.index('_claude_route_refusal_record(')
        branch = source.index("error_code == 'CLAUDE_NO_CHANGES'")
        reply = source.index('_claude_attach_no_change_reply(developer, parsed_cli_result)')
        last = source.index('_persist_claude_route_refusal(')
        self.assertLess(first, branch)
        self.assertLess(branch, reply)
        self.assertLess(reply, last)

    def test_dispatch_lease_wraps_the_delegates_not_the_writers(self):
        # The OpenCode and AGY delegates keep their direct-dispatch lease; the
        # failure writers moved out of them are plain functions under that lease.
        for delegate in (submission_cli.run_task_opencode_delegate,
                         submission_cli.run_task_agy_delegate):
            with self.subTest(delegate=delegate.__name__):
                self.assertTrue(hasattr(delegate, '__wrapped__'))
        for writer in (submission_cli._persist_opencode_adapter_failure,
                       submission_cli._persist_agy_route_refusal,
                       submission_cli._claude_route_refusal_record,
                       submission_cli._persist_claude_route_refusal,
                       submission_cli._persist_gw_agent_route_refusal):
            with self.subTest(writer=writer.__name__):
                self.assertFalse(hasattr(writer, '__wrapped__'))


class SnapshotCauseStoreTests(unittest.TestCase):
    """The OpenCode writer's record is accepted by the real TaskStore and reads back."""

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
        task_id = _record_pm_task(self.store)['task_id']
        developer = _dispatching('opencode', None, None, executor_task_id=executor_task_id)
        developer['state'] = 'DEVELOPER_PENDING'
        self.store.compare_and_update(task_id, expected={'developer': None},
                                      developer=developer)
        developer.update(state='DEVELOPER_DISPATCHING', provider_type='opencode-cli',
                         model='opencode/test-free',
                         max_tokens=opencode_direct_developer.MAX_OUTPUT_TOKENS)
        self.store.update(task_id, developer=developer)
        self.store.record_opencode_launch(task_id, assignment_id=developer['assignment_id'],
                                          pid=321, start_time='123456', pgid=321)
        return task_id

    def _write(self, task_id, exc):
        current = self.store.get(task_id)['developer']
        saved = submission_cli._persist_opencode_adapter_failure(
            self.store, task_id, copy.deepcopy(current), exc, model='opencode/test-free',
            expected_developer=current)
        stored = self.store.get(task_id)['developer']
        self.assertEqual(saved['developer'], stored)
        self.assertEqual(stored['error_code'], 'OPENCODE_ADAPTER_UNKNOWN')
        self.assertEqual(stored['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        return stored

    def test_real_store_accepts_and_returns_the_snapshot_cause(self):
        step, inner = 'a' + 'b' * 63, 'C' * 64
        digest = hashlib.sha256((step + '\0' + inner).encode('ascii')).hexdigest()[:8].upper()
        for executor, exc, expected in (
                ('executor-one', binding_refusal('opencode'), BINDING_CAUSE),
                ('executor-two', status_refusal('opencode'), STATUS_CAUSE),
                ('executor-three', _refusal({'snapshot_step': step, 'inner_code': inner,
                                             'git_subcommand': 'd' + 'e' * 31,
                                             'git_exit_status': 10 ** 40},
                                            code='OPENCODE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT'),
                 step.upper()[:26] + '__' + inner[:25] + '__H' + digest),
                ('executor-four', _refusal({'snapshot_step': 'a', 'inner_code': 'B',
                                            'git_exit_status': 10 ** 18},
                                           code='OPENCODE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT'),
                 'A__B__X1' + '0' * 18)):
            with self.subTest(expected=expected):
                stored = self._write(self._running_opencode_task(executor), exc)
                self.assertEqual(stored['error_cause'], expected)

    def test_real_store_record_without_snapshot_facts_has_no_cause(self):
        stored = self._write(self._running_opencode_task(),
                             plain_binding_refusal('opencode'))
        self.assertNotIn('error_cause', stored)


class OpenCodeDelegateRefusalTests(unittest.TestCase):
    """The whole OpenCode delegate, from dispatch to the stored failed record.

    The fixture is test_task_submission_cli's (a real Git D6 and TaskStore);
    only the OpenCode adapter run is replaced, and it raises the real route
    refusal.
    """

    setUp = cli_fixture.TaskSubmissionCLITests.setUp
    invoke = cli_fixture.TaskSubmissionCLITests.invoke
    _pm_task_with_opencode_assignment = (
        cli_fixture.TaskSubmissionCLITests._pm_task_with_opencode_assignment)
    _opencode_delegate_args = cli_fixture.TaskSubmissionCLITests._opencode_delegate_args

    def _delegate(self, exc):
        task = self._pm_task_with_opencode_assignment()
        with patch.dict(os.environ, {'HOME': str(self.home)}), \
                patch('llmtool.task_submission_cli.opencode_direct_developer.run',
                      side_effect=exc), \
                redirect_stdout(io.StringIO()):
            os.environ.pop('XDG_CONFIG_HOME', None)
            os.environ.pop('XDG_STATE_HOME', None)
            code = submission_cli.run_task_delegate(self._opencode_delegate_args(task))
        self.assertEqual(code, 1)
        store = TaskStore(Path(self.home) / '.local/state/llmtool/tasks')
        developer = store.get(task['task_id'])['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], 'OPENCODE_ADAPTER_UNKNOWN')
        return developer

    def test_snapshot_refusal_is_stored_with_its_cause(self):
        developer = self._delegate(binding_refusal('opencode'))
        self.assertEqual(developer['error_cause'], BINDING_CAUSE)

    def test_refusal_without_snapshot_facts_is_stored_without_a_cause(self):
        developer = self._delegate(plain_binding_refusal('opencode'))
        self.assertNotIn('error_cause', developer)


if __name__ == '__main__':
    unittest.main()
