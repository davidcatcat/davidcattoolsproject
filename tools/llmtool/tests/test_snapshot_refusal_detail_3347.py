"""#3347: a Git snapshot refusal keeps metadata-only detail of the failed read.

The route refusal code stays the same. The facts add a fixed step word, the
Git subcommand word and exit status when Git ran, and the inner fixed code. No
stderr text, path or raw Git output is ever kept. The AGY and Claude refusal
handlers store the detail as one fixed ``developer.error_cause`` code.
"""

import contextlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import task_completion, task_store, task_submission_cli, worker_dispatch
from llmtool.developer_routes import base as route_base
from llmtool.developer_routes.base import (
    DeveloperRoute, RouteError, capture_snapshot, run_route, snapshot_failure_facts,
    snapshot_refusal_cause,
)
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore

try:
    import test_agy_route_wiring
    import test_claude_failure_evidence
except ImportError:
    from tests import test_agy_route_wiring
    from tests import test_claude_failure_evidence

try:
    import review_trust_fixture
    import worker_policy_fixture
except ImportError:
    from tests import review_trust_fixture
    from tests import worker_policy_fixture

GIT = '/usr/bin/git'
COLLECT = 'llmtool.developer_routes.base.task_completion.collect_git_snapshot'
STATUS_PATHS = 'llmtool.developer_routes.base._git_status_paths'
PRIVATE = 'private-detail'


def setUpModule():
    review_trust_fixture.start_module()
    worker_policy_fixture.start_module()


def tearDownModule():
    worker_policy_fixture.stop_module()
    review_trust_fixture.stop_module()


class FakeRoute(DeveloperRoute):
    name = 'FAKE'
    worker_key = 'fake'
    family = 'test-family'

    def validate_profile(self, model, effort):
        if (model, effort) != ('fake-model', 'low'):
            raise RouteError('FAKE_PROFILE_INVALID')
        return model, effort

    def build_argv(self, executable, request):
        return [executable, 'run']

    def build_env(self, tmpdir):
        return {'TMPDIR': tmpdir}

    def parse_output(self, stdout, stderr, log_text):
        return {'status': 'DONE', 'summary': 'ok', 'session_id': 'session_1234',
                'usage': {'total_tokens': 3}}

    def verified_model(self, log_text, requested):
        return log_text or requested

    def quota_exhausted(self, parsed, stderr):
        return stderr == b'quota'


class FakeBoundary:
    def prepare(self, root, write_paths, state_dirs=()):
        return ['/boundary'], 'a' * 64

    def verify(self, root, write_paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': 'a' * 64, 'probes': []}


def _quiet(*args):
    subprocess.run([GIT, *args], check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)


def _init_repo(root):
    """A real repository with one commit; returns the matching route request."""
    _quiet('init', str(root))
    _quiet('-C', str(root), 'config', 'user.name', 'Test')
    _quiet('-C', str(root), 'config', 'user.email', 'test@example.invalid')
    (root / 'out.txt').write_text('before\n')
    _quiet('-C', str(root), 'add', 'out.txt')
    _quiet('-C', str(root), 'commit', '-m', 'initial')
    branch = subprocess.check_output([GIT, '-C', str(root), 'branch', '--show-current'],
                                     text=True).strip()
    head = subprocess.check_output([GIT, '-C', str(root), 'rev-parse', 'HEAD'],
                                   text=True).strip()
    return {'root': str(root), 'model': 'fake-model', 'effort': 'low',
            'expected_branch': branch, 'expected_head': head,
            'write_paths': ['out.txt'], 'executable': '/fake/cli',
            'log_path': '/nonexistent/fake-log'}


def _refs_read(args):
    return args[0] == 'for-each-ref' and 'refs/stash' not in args


def _wrapped_git(predicate, action, nth=1):
    """A _git that runs ``action(args)`` for the nth call the predicate selects.

    ``action`` raises, or returns the bytes the caller then reads (a refs read
    that fails once models a ref or packed-refs rewrite racing the read).
    """
    real = task_completion._git
    seen = {'count': 0}

    def wrapper(root, args, **kwargs):
        if predicate(args):
            seen['count'] += 1
            if seen['count'] == nth:
                return action(args)
        return real(root, args, **kwargs)

    return wrapper


def _fail_with_exit(code):
    def action(args):
        raise task_completion._git_error('GIT_INSPECTION_FAILED', args, code)
    return action


class GitReadFailureMetadataTests(unittest.TestCase):
    def test_subcommand_word_is_a_closed_set(self):
        for args, word in ((('rev-parse', '--verify', 'HEAD'), 'REV_PARSE'),
                           (('--no-pager', 'status', '--porcelain=v1'), 'STATUS'),
                           (('for-each-ref', 'refs/stash'), 'FOR_EACH_REF'),
                           (('private-subcommand', 'x'), 'OTHER'),
                           ((), 'OTHER'), ((42,), 'OTHER')):
            with self.subTest(args=args):
                self.assertEqual(task_completion.git_subcommand_word(args), word)

    def test_failed_git_exit_names_subcommand_and_exit_status_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'repo'
            root.mkdir()
            _quiet('init', str(root))
            with self.assertRaises(LLMToolError) as caught:
                task_completion._git(str(root), ('rev-parse', '--verify', 'HEAD'), limit=4096)
            error = caught.exception
            self.assertEqual(error.completion_code, 'GIT_INSPECTION_FAILED')
            self.assertEqual(error.git_subcommand, 'REV_PARSE')
            self.assertIs(type(error.git_exit_status), int)
            self.assertGreater(error.git_exit_status, 0)
            rendered = repr(sorted(vars(error).items())) + str(error)
            self.assertNotIn(str(root), rendered)
            self.assertNotIn('HEAD', rendered)

    def test_git_that_did_not_run_has_no_subcommand_or_exit_status(self):
        with mock.patch.object(task_completion.subprocess, 'Popen',
                               side_effect=OSError(PRIVATE)):
            with self.assertRaises(LLMToolError) as caught:
                task_completion._git('.', ('status',), limit=4096)
        error = caught.exception
        self.assertEqual(error.completion_code, 'GIT_INSPECTION_UNAVAILABLE')
        self.assertFalse(hasattr(error, 'git_subcommand'))
        self.assertFalse(hasattr(error, 'git_exit_status'))
        self.assertNotIn(PRIVATE, repr(vars(error)) + str(error))

    def test_error_builder_keeps_only_a_valid_exit_status(self):
        for status, kept in ((0, True), (128, True), (255, True), (256, False),
                             (-9, False), (True, False), (None, False), ('1', False)):
            with self.subTest(status=status):
                error = task_completion._git_error('GIT_INSPECTION_FAILED', ('status',), status)
                self.assertEqual(hasattr(error, 'git_exit_status'), kept)
                self.assertEqual(error.git_subcommand, 'STATUS')


class SnapshotFactsTests(unittest.TestCase):
    def test_facts_hold_only_fixed_words_a_small_int_and_a_fixed_code(self):
        class Hostile(LLMToolError):
            completion_code = '/tmp/' + PRIVATE
            git_subcommand = '/tmp/' + PRIVATE
            git_exit_status = 1000
            snapshot_step = '/tmp/' + PRIVATE

        facts = snapshot_failure_facts(Hostile(PRIVATE))
        self.assertEqual(facts, {'snapshot_step': 'UNKNOWN',
                                 'inner_code': 'UNCODED_LLMTOOL_ERROR'})
        self.assertEqual(snapshot_failure_facts(OSError(PRIVATE), 'TREE_WALK'),
                         {'snapshot_step': 'TREE_WALK', 'inner_code': 'NON_LLMTOOL_ERROR'})
        self.assertEqual(snapshot_failure_facts(OSError(PRIVATE), 'not-a-step'),
                         {'snapshot_step': 'UNKNOWN', 'inner_code': 'NON_LLMTOOL_ERROR'})
        error = task_completion._git_error('GIT_INSPECTION_FAILED', ('status',), True)
        self.assertEqual(snapshot_failure_facts(error, 'PORCELAIN_STATUS'),
                         {'snapshot_step': 'PORCELAIN_STATUS',
                          'inner_code': 'GIT_INSPECTION_FAILED', 'git_subcommand': 'STATUS'})
        # An exit status without a subcommand word means Git did not run: dropped.
        bare = LLMToolError(PRIVATE)
        bare.git_exit_status = 3
        self.assertNotIn('git_exit_status', snapshot_failure_facts(bare))

    def test_route_error_code_is_the_inner_code(self):
        self.assertEqual(snapshot_failure_facts(RouteError('ROUTE_SNAPSHOT_INVALID'))['inner_code'],
                         'ROUTE_SNAPSHOT_INVALID')

    def test_cause_code_forms(self):
        self.assertEqual(
            snapshot_refusal_cause({
                'git_state_label': 'SNAPSHOT', 'snapshot_step': 'REFS',
                'inner_code': 'GIT_INSPECTION_FAILED', 'git_subcommand': 'FOR_EACH_REF',
                'git_exit_status': 128}),
            'REFS_FOR_EACH_REF_X128_GIT_INSPECTION_FAILED')
        self.assertEqual(
            snapshot_refusal_cause({'snapshot_step': 'PORCELAIN_STATUS',
                                    'inner_code': 'GIT_INSPECTION_UNAVAILABLE'}),
            'PORCELAIN_STATUS_NOGIT_XNA_GIT_INSPECTION_UNAVAILABLE')
        self.assertEqual(
            snapshot_refusal_cause({'snapshot_step': 'UNKNOWN',
                                    'inner_code': 'NON_LLMTOOL_ERROR'}),
            'UNKNOWN_NOGIT_XNA_NON_LLMTOOL_ERROR')

    def test_cause_code_refuses_invalid_facts(self):
        for facts in (None, {}, [], {'git_state_label': 'SNAPSHOT'},
                      {'snapshot_step': 'ELSEWHERE', 'inner_code': 'GIT_INSPECTION_FAILED'},
                      {'snapshot_step': 'REFS', 'inner_code': 'lower case'},
                      {'snapshot_step': 'REFS', 'inner_code': '/tmp/' + PRIVATE},
                      {'snapshot_step': 'REFS', 'inner_code': None}):
            with self.subTest(facts=facts):
                self.assertIsNone(snapshot_refusal_cause(facts))

    def test_cause_code_always_fits_the_store_rule(self):
        subcommands = (None, *sorted(set(task_completion.GIT_SUBCOMMAND_WORDS.values())),
                       'OTHER')
        for step in route_base.SNAPSHOT_STEPS + ('UNKNOWN',):
            for subcommand in subcommands:
                for inner in ('GIT_INSPECTION_FAILED', 'A' * 48):
                    facts = {'snapshot_step': step, 'inner_code': inner}
                    if subcommand is not None:
                        facts.update(git_subcommand=subcommand, git_exit_status=255)
                    with self.subTest(step=step, subcommand=subcommand, inner=inner):
                        cause = snapshot_refusal_cause(facts)
                        self.assertIsNotNone(cause)
                        self.assertLessEqual(len(cause), 64)
                        self.assertIsNotNone(task_store._ERROR_CAUSE.fullmatch(cause))


class CaptureSnapshotStepTests(unittest.TestCase):
    def _capture(self, predicate, action):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'repo'
            root.mkdir()
            _init_repo(root)
            with mock.patch.object(task_completion, '_git', _wrapped_git(predicate, action)):
                with self.assertRaises(Exception) as caught:
                    capture_snapshot(root)
        return caught.exception

    def test_each_git_read_names_its_step_subcommand_and_exit_status(self):
        for step, subcommand, predicate in (
                ('GIT_IDENTITY', 'BRANCH', lambda a: a[0] == 'branch'),
                ('GIT_IDENTITY', 'REV_PARSE', lambda a: a[0] == 'rev-parse' and '--git-dir' in a),
                ('GIT_IDENTITY', 'REV_PARSE', lambda a: a[0] == 'rev-parse' and 'HEAD' in a),
                ('REFS', 'FOR_EACH_REF', _refs_read),
                ('REFS', 'WORKTREE', lambda a: a[0] == 'worktree'),
                ('REFS', 'REV_LIST', lambda a: a[0] == 'rev-list'),
                ('REFS', 'FOR_EACH_REF', lambda a: a[0] == 'for-each-ref' and 'refs/stash' in a),
                ('STATUS', 'LS_FILES', lambda a: a[0] == 'ls-files')):
            with self.subTest(step=step, subcommand=subcommand):
                error = self._capture(predicate, _fail_with_exit(128))
                # The route code of the inner failure is unchanged.
                self.assertIsInstance(error, RouteError)
                self.assertEqual(error.code, 'ROUTE_GIT_INSPECTION_FAILED')
                self.assertEqual(snapshot_failure_facts(error), {
                    'snapshot_step': step, 'inner_code': 'GIT_INSPECTION_FAILED',
                    'git_subcommand': subcommand, 'git_exit_status': 128})

    def test_tree_walk_failure_names_its_step_and_a_generic_code(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'repo'
            root.mkdir()
            _init_repo(root)
            with mock.patch.object(route_base.os, 'walk', side_effect=OSError(PRIVATE)):
                with self.assertRaises(OSError) as caught:
                    capture_snapshot(root)
        facts = snapshot_failure_facts(caught.exception)
        self.assertEqual(facts, {'snapshot_step': 'TREE_WALK',
                                 'inner_code': 'NON_LLMTOOL_ERROR'})

    def test_unparsable_refs_output_is_a_generic_refs_failure(self):
        error = self._capture(_refs_read, lambda args: b'garbage\n')
        self.assertIsInstance(error, ValueError)
        self.assertEqual(snapshot_failure_facts(error), {
            'snapshot_step': 'REFS', 'inner_code': 'NON_LLMTOOL_ERROR'})


class RunRouteRefusalDetailTests(unittest.TestCase):
    def setUp(self):
        self.route = FakeRoute({})
        self.request = {'root': '.', 'model': 'fake-model', 'effort': 'low',
                        'expected_branch': 'task', 'expected_head': 'a' * 40,
                        'write_paths': ['out.txt'], 'executable': '/fake/cli',
                        'log_path': '/nonexistent/fake-log'}
        self.git = task_completion.GitSnapshot('/root', '/git', 'task', 'a' * 40, True)
        self.snap = {'files': {'out.txt': (0o600, 'old')}, 'git_state': {'head': 'a' * 40}}

    def _refusal(self, *, snapshots, git_calls=None, collect=None, status_paths=None):
        started = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch(COLLECT, **(collect or {'return_value': self.git})))
            if git_calls is not None:
                stack.enter_context(
                    mock.patch.object(task_completion, '_git', side_effect=git_calls))
            if status_paths is not None:
                stack.enter_context(mock.patch(STATUS_PATHS, **status_paths))
            with self.assertRaises(RouteError) as caught:
                run_route(self.route, self.request, gate=lambda: True,
                          runner=lambda *args: started.append(args) or (0, b'ok', b''),
                          boundary=FakeBoundary(), snapshot=mock.Mock(side_effect=snapshots))
        return caught.exception, started

    def _status_facts(self, label, **extra):
        facts = {'git_state_label': label, 'snapshot_step': 'PORCELAIN_STATUS'}
        facts.update(extra)
        return facts

    def test_status_failure_before_git_ran_names_no_subcommand(self):
        unavailable = task_completion._git_error('GIT_INSPECTION_UNAVAILABLE')
        for snapshots, git_calls, label in (
                ((self.snap,), [unavailable], 'PRE_SPAWN_SNAPSHOT'),
                ((self.snap, self.snap), [b'', unavailable], 'SNAPSHOT')):
            with self.subTest(label=label):
                error, _ = self._refusal(snapshots=snapshots, git_calls=git_calls)
                self.assertEqual(error.code, f'FAKE_GIT_STATE_CHANGED_{label}')
                self.assertEqual(error.facts, self._status_facts(
                    label, inner_code='GIT_INSPECTION_UNAVAILABLE'))

    def test_status_failure_after_git_ran_names_subcommand_and_exit_status(self):
        failed = task_completion._git_error(
            'GIT_INSPECTION_FAILED', ('status', '--porcelain=v1'), 128)
        for snapshots, git_calls, label in (
                ((self.snap,), [failed], 'PRE_SPAWN_SNAPSHOT'),
                ((self.snap, self.snap), [b'', failed], 'SNAPSHOT')):
            with self.subTest(label=label):
                error, _ = self._refusal(snapshots=snapshots, git_calls=git_calls)
                self.assertEqual(error.code, f'FAKE_GIT_STATE_CHANGED_{label}')
                self.assertEqual(error.facts, self._status_facts(
                    label, inner_code='GIT_INSPECTION_FAILED',
                    git_subcommand='STATUS', git_exit_status=128))

    def test_malformed_status_result_after_git_ran_names_the_status_subcommand(self):
        for snapshots, git_calls, label in (
                ((self.snap,), [b'??x\0'], 'PRE_SPAWN_SNAPSHOT'),
                ((self.snap, self.snap), [b'', b'??x\0'], 'SNAPSHOT'),
                ((self.snap, self.snap), [b'', b'R  new.txt\0'], 'SNAPSHOT')):
            with self.subTest(label=label, calls=git_calls):
                error, _ = self._refusal(snapshots=snapshots, git_calls=git_calls)
                self.assertEqual(error.code, f'FAKE_GIT_STATE_CHANGED_{label}')
                self.assertEqual(error.facts, self._status_facts(
                    label, inner_code='ROUTE_GIT_STATUS_INVALID',
                    git_subcommand='STATUS', git_exit_status=0))

    def test_binding_and_identity_read_failures_name_the_identity_step(self):
        failed = task_completion._git_error(
            'GIT_INSPECTION_FAILED', ('rev-parse', '--show-toplevel'), 128)
        expected = {'snapshot_step': 'GIT_IDENTITY', 'inner_code': 'GIT_INSPECTION_FAILED',
                    'git_subcommand': 'REV_PARSE', 'git_exit_status': 128}
        error, started = self._refusal(snapshots=(self.snap,), collect={'side_effect': failed})
        self.assertEqual(error.code, 'FAKE_D6_BINDING_INVALID')
        self.assertEqual(error.facts, expected)
        self.assertEqual(started, [])
        error, started = self._refusal(
            snapshots=(self.snap, self.snap), collect={'side_effect': (self.git, failed)},
            status_paths={'return_value': ()})
        self.assertEqual(error.code, 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
        self.assertEqual(error.facts, dict(expected, git_state_label='SNAPSHOT'))
        self.assertEqual(len(started), 1)

    def test_injected_snapshot_failures_use_fixed_generic_facts(self):
        for snapshots, label, started_count in (
                ((OSError(PRIVATE),), 'PRE_SPAWN_SNAPSHOT', 0),
                ((self.snap, OSError(PRIVATE)), 'SNAPSHOT', 1),
                ((self.snap, LLMToolError(PRIVATE)), 'SNAPSHOT', 1)):
            with self.subTest(label=label, snapshots=len(snapshots)):
                error, started = self._refusal(snapshots=snapshots,
                                               status_paths={'return_value': ()})
                self.assertEqual(error.code, f'FAKE_GIT_STATE_CHANGED_{label}')
                self.assertEqual(error.facts['git_state_label'], label)
                self.assertEqual(error.facts['snapshot_step'], 'UNKNOWN')
                self.assertIn(error.facts['inner_code'],
                              ('NON_LLMTOOL_ERROR', 'UNCODED_LLMTOOL_ERROR'))
                self.assertEqual(len(started), started_count)
                self.assertNotIn(PRIVATE, repr(error.facts) + str(error))

    def test_difference_labels_keep_their_original_facts(self):
        changed = {'files': self.snap['files'], 'git_state': {'head': 'b' * 40}}
        error, _ = self._refusal(snapshots=(self.snap, changed),
                                 status_paths={'return_value': ()})
        self.assertEqual(error.code, 'FAKE_GIT_STATE_CHANGED_HEAD')
        self.assertEqual(error.facts, {'git_state_label': 'HEAD'})


class RealRepositoryRaceTests(unittest.TestCase):
    """A refs read that fails once, as a ref or packed-refs rewrite racing it."""

    def setUp(self):
        self.route = FakeRoute({})

    def _run(self, nth, runner_calls):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'repo'
            root.mkdir()
            request = _init_repo(root)

            def runner(*args):
                runner_calls.append(args)
                return 0, b'output', b''

            wrapper = _wrapped_git(_refs_read, _fail_with_exit(128), nth=nth)
            with mock.patch.object(task_completion, '_git', wrapper):
                with self.assertRaises(RouteError) as caught:
                    run_route(self.route, request, gate=lambda: True, runner=runner,
                              boundary=FakeBoundary(), snapshot=capture_snapshot)
            self.assertNotIn(str(root), repr(caught.exception.facts) + str(caught.exception))
        return caught.exception

    def test_pre_spawn_refs_read_failure_records_step_and_inner_code(self):
        calls = []
        error = self._run(1, calls)
        self.assertEqual(error.code, 'FAKE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT')
        self.assertEqual(error.facts, {
            'git_state_label': 'PRE_SPAWN_SNAPSHOT', 'snapshot_step': 'REFS',
            'inner_code': 'GIT_INSPECTION_FAILED', 'git_subcommand': 'FOR_EACH_REF',
            'git_exit_status': 128})
        self.assertEqual(calls, [])

    def test_post_run_refs_read_failure_records_step_and_inner_code(self):
        calls = []
        error = self._run(2, calls)
        self.assertEqual(error.code, 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
        self.assertEqual(error.facts, {
            'git_state_label': 'SNAPSHOT', 'snapshot_step': 'REFS',
            'inner_code': 'GIT_INSPECTION_FAILED', 'git_subcommand': 'FOR_EACH_REF',
            'git_exit_status': 128})
        self.assertEqual(len(calls), 1)


class DeveloperRecordTests(unittest.TestCase):
    """The AGY and Claude refusal handlers keep the facts in developer.error_cause."""

    FACTS = {'git_state_label': 'SNAPSHOT', 'snapshot_step': 'REFS',
             'inner_code': 'GIT_INSPECTION_FAILED', 'git_subcommand': 'FOR_EACH_REF',
             'git_exit_status': 128}

    def test_store_accepts_error_cause_as_an_optional_developer_field(self):
        self.assertIn('error_cause', task_store._DEVELOPER_OPTIONAL_FIELDS)

    def test_refusal_facts_become_one_validated_fixed_code(self):
        developer = {'state': 'BLOCKED', 'error_code': 'CLAUDE_GIT_STATE_CHANGED_SNAPSHOT'}
        task_submission_cli._attach_snapshot_cause(
            developer, RouteError('CLAUDE_GIT_STATE_CHANGED_SNAPSHOT', facts=self.FACTS))
        self.assertEqual(developer['error_cause'],
                         'REFS_FOR_EACH_REF_X128_GIT_INSPECTION_FAILED')
        self.assertIsNotNone(task_store._ERROR_CAUSE.fullmatch(developer['error_cause']))
        self.assertEqual(developer['error_code'], 'CLAUDE_GIT_STATE_CHANGED_SNAPSHOT')

    def test_refusals_without_snapshot_detail_leave_the_record_unchanged(self):
        for exc in (RouteError('CLAUDE_QUOTA_EXHAUSTED', facts={'gateway_code': 'X'}),
                    RouteError('CLAUDE_GIT_STATE_CHANGED_HEAD',
                               facts={'git_state_label': 'HEAD'}),
                    RouteError('CLAUDE_TIMEOUT'), OSError(PRIVATE)):
            with self.subTest(exc=type(exc).__name__):
                developer = {'state': 'BLOCKED'}
                task_submission_cli._attach_snapshot_cause(developer, exc)
                self.assertEqual(developer, {'state': 'BLOCKED'})


class DurableTaskRecordTests(unittest.TestCase):
    """The real AGY and Claude refusal handlers persist the cause on the Task record.

    Both cases run the real delegate and refusal handler against a real
    TaskStore in a temporary directory, then read the Task back through a new
    TaskStore on the same directory. Only external launch and configuration
    boundaries are replaced; no record is built by hand for the store.
    """

    ROUTE_CODE = {'AGY': 'AGY_GIT_STATE_CHANGED_SNAPSHOT',
                  'CLAUDE': 'CLAUDE_GIT_STATE_CHANGED_SNAPSHOT'}

    def _status_refusal(self, route_name):
        """A real run_route refusal: the post-run porcelain status read fails after Git ran."""
        route = FakeRoute({})
        route.name = route_name
        git = task_completion.GitSnapshot('/root', '/git', 'task', 'a' * 40, True)
        snap = {'files': {'out.txt': (0o600, 'old')}, 'git_state': {'head': 'a' * 40}}
        request = {'root': '.', 'model': 'fake-model', 'effort': 'low',
                   'expected_branch': 'task', 'expected_head': 'a' * 40,
                   'write_paths': ['out.txt'], 'executable': '/fake/cli',
                   'log_path': '/nonexistent/fake-log'}
        failed = task_completion._git_error(
            'GIT_INSPECTION_FAILED', ('status', '--porcelain=v1'), 128)
        with mock.patch(COLLECT, return_value=git):
            with mock.patch.object(task_completion, '_git', side_effect=[b'', failed]):
                with self.assertRaises(RouteError) as caught:
                    run_route(route, request, gate=lambda: True,
                              runner=lambda *args: (0, b'ok', b''),
                              boundary=FakeBoundary(), snapshot=mock.Mock(side_effect=[snap, snap]))
        return caught.exception

    def _assert_persisted_cause(self, record, code, cause):
        developer = record['developer']
        self.assertEqual((developer['state'], developer['error_code']), ('BLOCKED', code))
        self.assertEqual(developer['error_cause'], cause)
        self.assertIsNotNone(task_store._ERROR_CAUSE.fullmatch(developer['error_cause']))
        # Fixed code only: no stderr text and no path or raw Git output in the record.
        self.assertNotIn('stderr_excerpt', developer)
        self.assertNotIn(PRIVATE, json.dumps(record))

    def test_agy_refusal_handler_persists_the_cause_on_the_task_record(self):
        refusal = self._status_refusal('AGY')
        self.assertEqual(refusal.code, self.ROUTE_CODE['AGY'])
        case = test_agy_route_wiring.AgyRouteWiringTests(
            methodName='test_record_pm_accepts_agy_recommendation')
        decision = worker_dispatch.PolicyDecision(
            worker_key='agy', allowed=True, reason_code='OWNER_POLICY_ALLOWED',
            policy_sha256='f' * 64)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / 'tasks'
            with mock.patch.object(task_submission_cli, '_agy_developer_profile',
                                   return_value=('gemini-test', 'high')):
                status, _task, events, _prompts = case._run_agy_delegate(
                    route_error=refusal, store=TaskStore(root), decisions=(decision,) * 4)
            self.assertEqual(status, 1)
            self.assertEqual(events, [])
            # A new store on the same directory: the durable record, not a returned value.
            persisted = TaskStore(root).get('a' * 32)
        self._assert_persisted_cause(
            persisted, self.ROUTE_CODE['AGY'],
            'PORCELAIN_STATUS_STATUS_X128_GIT_INSPECTION_FAILED')

    def test_claude_refusal_handler_persists_the_cause_on_the_task_record(self):
        # A real Git D6 and the real run_route: a refs read fails once after the
        # fake Claude process ran, as a ref or packed-refs rewrite racing the read.
        case = test_claude_failure_evidence.ClaudeFailureEvidenceTests(
            methodName='test_subtype_enum_matches_the_store')
        self.addCleanup(case.doCleanups)
        inner = test_claude_failure_evidence._process(0, test_claude_failure_evidence._cli())
        armed = []

        def process(*args):
            armed.append(True)
            return inner(*args)

        process.last_cleanup_status = 'CONFIRMED'
        wrapper = _wrapped_git(lambda args: bool(armed) and _refs_read(args),
                               _fail_with_exit(128))
        with mock.patch.object(task_completion, '_git', wrapper):
            status, store, _printed = case._run(process)
        self.assertEqual(status, 1)
        self.assertEqual(len(armed), 1)
        persisted = TaskStore(store.root).get(test_claude_failure_evidence._TASK_ID)
        self._assert_persisted_cause(
            persisted, self.ROUTE_CODE['CLAUDE'],
            'REFS_FOR_EACH_REF_X128_GIT_INSPECTION_FAILED')

    def test_claude_refusal_handler_persists_a_status_failure_cause(self):
        # The same handler for a post-run porcelain status read that fails after
        # Git ran (the collect_git_snapshot status read has no --ignored flag).
        case = test_claude_failure_evidence.ClaudeFailureEvidenceTests(
            methodName='test_subtype_enum_matches_the_store')
        self.addCleanup(case.doCleanups)
        inner = test_claude_failure_evidence._process(0, test_claude_failure_evidence._cli())
        armed = []

        def process(*args):
            armed.append(True)
            return inner(*args)

        process.last_cleanup_status = 'CONFIRMED'
        wrapper = _wrapped_git(
            lambda args: bool(armed) and args[0] == 'status' and '--ignored' in args,
            _fail_with_exit(128))
        with mock.patch.object(task_completion, '_git', wrapper):
            status, store, _printed = case._run(process)
        self.assertEqual(status, 1)
        persisted = TaskStore(store.root).get(test_claude_failure_evidence._TASK_ID)
        self._assert_persisted_cause(
            persisted, self.ROUTE_CODE['CLAUDE'],
            'PORCELAIN_STATUS_STATUS_X128_GIT_INSPECTION_FAILED')


if __name__ == '__main__':
    unittest.main()
