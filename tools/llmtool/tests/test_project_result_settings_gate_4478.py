"""#4478: piece 3 of the #2793 note on programs started in a project worktree,
as the Advisor narrowed it (note project-worktree-git-start-result-2793.md).

Pinned:
- In project mode, taking a result (the direct result step and task
  complete) runs the protected runner's worktree check on the registered root
  and common directory before its first Git read: a clean filter named by the
  worktree's settings (with a matching attribute) refuses with
  PROJECT_GIT_SETTING_REFUSED and the filter's marker program is not started;
  a gitlink in the index refuses with PROJECT_GIT_TREE_REFUSED.
- A route run checks again after the Developer process has ended and before
  the after-run snapshot, so a setting written during the run refuses before
  any read.
- An own-repository Task takes its result as on main, with no check run.
- F1: a project Task's start binding finds its registration by file reads
  and runs the check before its first Git read; a clean filter refuses there
  and its marker is not written. An own Task's binding reads no pointer.
- Security v91 F1: every call of the start binding in the module passes the
  Task's project (or has the record give it); run_task_delegate for the home
  LLM (gw-agent) and OpenCode and the repair-cap probes refuse before any
  Git, and a Task that cannot be read still binds as its record's project.
- Security v92 F1: when the registration is missing, unreadable or
  invalid, run_task_delegate for the home LLM and OpenCode refuses
  D6_SOURCE_BINDING_MISMATCH before any Git (no marker), for a Task naming
  its project and for a Task that cannot be read; only a root that file
  reads show to be a worktree of llmtool's own repository goes on as on
  main. An own Task's dispatch binds as on main, with no check.
- F2: after an OpenCode run and after a Codex run (normal and recovery
  path), the check runs before the first Git read; a setting the Developer
  wrote during the run refuses with the runner's code and no marker.
- F3: the text route's apply check runs the check before its first Git read
  and raises the runner's refusal; no marker.
- Debug pr-4520 G1-G4 (security F1 at 00246c61): on every home LLM failure
  path after the launch (post-run refusal, timeout, runner or collect
  failure, output too large, fault, interruption) the check runs before the
  partial settle; a refusal skips the settle, the record keeps the check's
  code (the failure it ended as its cause), no Git runs and no marker.
- Debug G5: the Codex direct run checks after its process ends and before
  its own change scan; a refusal keeps its code and starts no Git.
- Debug G6-G8: a project Task on a remote Claude host is refused at the
  start with PROJECT_DEVELOPER_ROUTE_UNSUPPORTED before any Git; an own
  Task goes on as on main.

Each refusal has a control showing that the unprotected read on the same
fixture does start the marker program (or that the gitlink is really in the
index). The marker program is test-owned and only creates a marker file. No
test reaches the network; the origin below is a fixed example address that is
never contacted.
"""

import ast
import contextlib
import copy
import inspect
import io
import os
import subprocess
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import codex_direct_developer
from llmtool import opencode_direct_developer
from llmtool import place_run as place_run_module
from llmtool import project_git_runner
from llmtool import task_completion
from llmtool import task_submission_cli as cli
from llmtool.developer_routes import base as route_base
from llmtool.errors import LLMToolError


TASK_ID = '1' * 32
RUN_ID = '2' * 32
CONTRACT_DIGEST = '4' * 64
SOURCE_SHA = 'a' * 40
MAIN_SHA = 'e' * 40
EXECUTOR = 'executor-1'
PROJECT = 'alpha'
ORIGIN = 'https://github.com/example-owner/example-repo.git'


def fixture_git(cwd, *args):
    """Plain Git for building the fixture (no protective switch)."""
    env = {'PATH': '/usr/bin:/bin', 'HOME': str(cwd), 'LC_ALL': 'C',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
           'GIT_AUTHOR_NAME': 'fixture', 'GIT_AUTHOR_EMAIL': 'fixture@invalid',
           'GIT_COMMITTER_NAME': 'fixture', 'GIT_COMMITTER_EMAIL': 'fixture@invalid'}
    return subprocess.run(['/usr/bin/git', *args], cwd=str(cwd), env=env, check=True,
                          stdin=subprocess.DEVNULL, capture_output=True,
                          text=True).stdout.strip()


class _Store:
    """The small TaskStore surface these steps use."""

    def __init__(self, record):
        self.record = copy.deepcopy(record)

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise AssertionError('unexpected Task read')
        return copy.deepcopy(self.record)

    def compare_and_update(self, task_id, *, expected, **updates):
        for key, value in expected.items():
            if self.record.get(key) != value:
                raise AssertionError('unexpected expected state for ' + key)
        self.record.update(copy.deepcopy(updates))
        return copy.deepcopy(self.record)

    def update(self, task_id, **updates):
        self.record.update(copy.deepcopy(updates))
        return copy.deepcopy(self.record)


def task_record(root, common_dir, *, project_id=None, direct=False):
    admission = {
        'task_id': TASK_ID, 'run_id': RUN_ID, 'contract_digest': CONTRACT_DIGEST,
        'executor_task_id': EXECUTOR, 'executor_identity': 'opencode-developer',
        'executor_session_ref': 'session-ref', 'executor_native_session_id': None,
        'executor_native_session': 'UNKNOWN', 'execution_mode': 'DIRECT_D6',
        'root': root, 'common_dir': common_dir, 'branch': 'main',
        'source_sha': SOURCE_SHA, 'result_head': None,
    }
    developer = {
        'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'opencode',
        'model': 'opencode-model', 'session_id': 'dev-' + '5' * 32,
        'source_sha': SOURCE_SHA, 'artifact': 'diff\n', 'artifact_sha256': 'f' * 64,
        'execution': {'status': 'SUCCEEDED', 'process_exit_code': 0,
                      'native_session_id': None, 'usage_source': 'UNKNOWN'},
        'read_paths': ['a.txt'], 'write_paths': ['a.txt'], 'usage': None,
    }
    if direct:
        developer['direct_result_callback'] = {
            'state': 'WAITING_EXECUTOR', 'executor_task_id': EXECUTOR,
            'evidence': {**admission, 'verification_state': 'NOT_STARTED',
                         'test_policy': 'LOCAL'},
            'missing_gates': [], 'pm_dispatch': 'NOT_STARTED', 'pm_response': None,
            'pm_recommendation': None, 'pm_usage': None, 'pm_error_code': None}
    record = {
        'schema_version': 2, 'task_id': TASK_ID, 'run_id': RUN_ID,
        'pm_session_id': 'pm-' + '3' * 32, 'pm_provider_profile': 'pm-profile',
        'pm_provider_type': 'openai-compatible', 'pm_model': 'pm-model',
        'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL', 'native_session_id': None,
        'state': 'PM_RESPONDED',
        'pm_route_binding': {'type': 'openai-compatible', 'model': 'pm-model',
                             'base_url': None},
        'created_at': '2026-01-01T00:00:00Z', 'updated_at': '2026-01-01T00:00:00Z',
        'task_contract': {}, 'task_binding': {'contract_digest': CONTRACT_DIGEST},
        'request': 'request', 'request_sha256': 'f' * 64, 'response': '{}',
        'usage': None, 'error_code': None, 'record_sha256': '0' * 64,
        'pm_assignment': None, 'developer': developer,
        'completion': {'executor_task_id': EXECUTOR, 'state': 'WAITING_EXECUTOR',
                       'pm_dispatch': 'NOT_STARTED', 'evidence': admission},
    }
    if project_id is not None:
        record['project_id'] = project_id
    return record


class _Case(unittest.TestCase):
    """A real repository on ``main`` whose attributes name ``filter=m``.

    The filter is not defined until a test (or the Developer stand-in) writes
    ``filter.m.clean``; an undefined filter is ignored by Git.
    """

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.marker = self.base / 'marker' / 'started'
        self.marker.parent.mkdir()
        self.program = self.base / 'clean-filter'
        # A test-owned program: it only creates the marker file and passes
        # its input through, as a clean filter must.
        self.program.write_text(f'#!/bin/sh\n: > "{self.marker}"\nexec cat\n',
                                encoding='utf-8')
        self.program.chmod(0o755)
        work = self.base / 'work'
        work.mkdir()
        fixture_git(work, 'init', '-q')
        fixture_git(work, 'symbolic-ref', 'HEAD', 'refs/heads/main')
        (work / '.gitattributes').write_text('* filter=m\n', encoding='utf-8')
        (work / 'a.txt').write_text('one\n', encoding='utf-8')
        fixture_git(work, 'add', '.gitattributes', 'a.txt')
        fixture_git(work, 'commit', '-q', '-m', 'one')
        self.root = str(work)
        self.common_dir = str(work / '.git')
        self.head = fixture_git(work, 'rev-parse', 'HEAD')
        self.registration = SimpleNamespace(
            project_id=PROJECT, llmtool_environment='NONE_PROJECT_WORKTREE',
            root=self.root, common_dir=self.common_dir)
        selection = SimpleNamespace(project_id=PROJECT,
                                    repository={'allowed_origins': (ORIGIN,)})
        self.patch(cli.trust, 'load_trust', return_value=selection)
        self.patch(cli.skill_gate, 'check_completion', return_value=None)
        self.patch(task_completion, 'validate_task_binding', return_value=None)

    def patch(self, *args, **kwargs):
        patcher = patch.object(*args, **kwargs)
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def plant_clean_filter(self):
        """Name the marker as the clean filter and make Git re-read a.txt.

        a.txt keeps its content; only its time changes, so a status read must
        pass the file through the clean filter to compare it.
        """
        fixture_git(self.root, 'config', 'filter.m.clean', str(self.program))
        path = Path(self.root) / 'a.txt'
        stamp = path.stat().st_mtime + 100
        os.utime(path, (stamp, stamp))

    def plant_gitlink(self):
        fixture_git(self.root, 'update-index', '--add', '--cacheinfo',
                    f'160000,{self.head},sub')

    def unprotected_read(self, **_kwargs):
        """The helper read a result step makes in the worktree (rows T1, C3)."""
        task_completion.collect_git_snapshot(self.root)
        raise AssertionError('the result was read')


class ResultTakingTests(_Case):
    """Rows T1 and C2/C3: the check runs before the first Git read."""

    def take(self, entry, project_id):
        self.patch(task_completion, 'read_d6_registration',
                   return_value=self.registration)
        if entry == 'direct':
            store = _Store(task_record(self.root, self.common_dir,
                                       project_id=project_id, direct=True))
            collect = self.patch(task_completion, 'collect_executor_worktree_result',
                                 side_effect=self.unprotected_read)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.run_task_direct_result_event(
                    TASK_ID, EXECUTOR, store=store), 1)
            state = store.record['developer']['direct_result_callback']
        else:
            store = _Store(task_record(self.root, self.common_dir, project_id=project_id))
            self.patch(cli, '_completion_repair_artifact_segments',
                       side_effect=AssertionError('repair segments read'))
            self.patch(cli, '_capture_trusted_main_pin',
                       side_effect=AssertionError('main pin read'))
            collect = self.patch(task_completion, 'collect_executor_result',
                                 side_effect=self.unprotected_read)
            args = Namespace(task_id=TASK_ID, executor_task=EXECUTOR,
                             reviewer_task=None, pr=None)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.run_task_complete(args, store=store), 1)
            state = store.record['completion']
        collect.assert_not_called()
        self.assertEqual(state['state'], 'WAITING_EXECUTOR')
        return state['missing_gates']

    def test_control_the_unprotected_read_starts_the_clean_filter(self):
        self.plant_clean_filter()
        task_completion.collect_git_snapshot(self.root)
        self.assertTrue(self.marker.exists())

    def test_clean_filter_refuses_taking_a_result_and_starts_nothing(self):
        self.plant_clean_filter()
        for entry in ('direct', 'complete'):
            with self.subTest(entry=entry):
                self.assertEqual(self.take(entry, PROJECT),
                                 [project_git_runner.SETTING_REFUSED])
                self.assertFalse(self.marker.exists())

    def test_gitlink_refuses_taking_a_result(self):
        self.plant_gitlink()
        self.assertIn(b'160000 ', task_completion._git(self.root, ('ls-files', '--stage')))
        for entry in ('direct', 'complete'):
            with self.subTest(entry=entry):
                self.assertEqual(self.take(entry, PROJECT),
                                 [project_git_runner.TREE_REFUSED])

    def test_own_task_takes_its_result_as_on_main_with_no_check(self):
        self.registration = SimpleNamespace(project_id=None, llmtool_environment=None,
                                            root=self.root, common_dir=self.common_dir)
        self.patch(project_git_runner, 'check_project_worktree',
                   side_effect=AssertionError('check run'))
        self.patch(cli, '_project_worktree_check', side_effect=AssertionError('check run'))
        self.patch(cli, '_capture_trusted_main_pin', return_value=None)
        self.patch(task_completion, 'ensure_main_commit', return_value=True)
        self.patch(cli, '_recollect_direct_worktree', return_value=None)
        self.patch(task_completion, 'run_bounded_worktree_tests',
                   return_value=[{'path': 'a.txt', 'status': 'FAILED', 'exit_code': 1}])
        result = {'source_sha': SOURCE_SHA, 'result_head': None, 'diff_sha256': 'b' * 64,
                  'changed_paths': ['a.txt'], 'root': self.root,
                  'common_dir': self.common_dir, 'branch': 'main'}
        self.patch(task_completion, 'read_d6_registration', return_value=self.registration)
        collect = self.patch(task_completion, 'collect_executor_worktree_result',
                             return_value=result)
        store = _Store(task_record(self.root, self.common_dir, direct=True))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.run_task_direct_result_event(TASK_ID, EXECUTOR,
                                                              store=store), 1)
        callback = store.record['developer']['direct_result_callback']
        self.assertEqual(callback['missing_gates'], ['TEST_FAILED'])
        collect.assert_called_once_with(
            task_id=EXECUTOR, expected_common_dir=self.common_dir,
            expected_root=self.root, expected_branch='main', source_sha=SOURCE_SHA,
            expected_result_head=None, task_binding={'contract_digest': CONTRACT_DIGEST},
            expected_agent='opencode-developer', expected_session_ref='session-ref',
            expected_native_session_id=None, read_paths=['a.txt'], write_paths=['a.txt'],
            artifact='diff\n', artifact_sha256='f' * 64)
        # A route run of an own Task keeps its runner unchanged.
        self.assertIs(cli._with_worktree_check(route_base.run_route, {}, self.registration,
                                               False), route_base.run_route)


class _Route:
    """A stand-in route: just enough of the route contract for run_route."""

    name = 'stub'

    def __init__(self, root, head):
        self.request = {'root': root, 'expected_branch': 'main', 'expected_head': head,
                        'write_paths': ['a.txt'], 'read_paths': ['a.txt'],
                        'executable': 'developer', 'model': 'model', 'effort': 'low',
                        'prompt': 'prompt', 'timeout': 60, 'state_dirs': ()}

    def validate_request(self, request):
        return dict(request)

    def configure_boundary(self, boundary):
        return boundary

    def prepare_files(self, tmpdir, value):
        pass

    def build_env(self, tmpdir):
        return {}

    def build_argv(self, executable, value):
        return [executable]

    def stdout_collector(self):
        return None

    def collect(self, tmpdir, value):
        pass

    def parse_output(self, stdout, stderr, log_text):
        raise AssertionError('output parsed after a refused check')


class RouteRunTests(_Case):
    """Rows S7 and S8: the check runs after the run, before the after-run snapshot."""

    def developer_writes_the_filter(self, argv, cwd, env, timeout):
        """The Developer process: it writes the clean filter setting, then ends."""
        self.plant_clean_filter()
        return 0, b'', b''

    def test_control_a_read_after_the_written_setting_starts_the_filter(self):
        self.developer_writes_the_filter(None, None, None, None)
        task_completion.collect_git_snapshot(self.root)
        self.assertTrue(self.marker.exists())

    def test_setting_written_during_the_run_refuses_before_the_after_snapshot(self):
        snapshots = []

        def snapshot(root):
            snapshots.append(root)
            return task_completion.collect_git_snapshot(root)

        boundary = SimpleNamespace(
            prepare=lambda root, paths, state_dirs: ((), 'f' * 64),
            verify=lambda root, paths, state_dirs, runner: {
                'verified': True, 'policy_sha256': 'f' * 64})
        route = _Route(self.root, self.head)
        task = {'task_id': TASK_ID, 'project_id': PROJECT}
        execute = cli._with_worktree_check(route_base.run_route, task, self.registration,
                                           True)
        self.assertIsNot(execute, route_base.run_route)
        with self.assertRaises(route_base.RouteError) as caught:
            execute(route, route.request, gate=lambda: True,
                    runner=self.developer_writes_the_filter, boundary=boundary,
                    snapshot=snapshot)
        self.assertEqual(caught.exception.code, project_git_runner.SETTING_REFUSED)
        self.assertEqual(snapshots, [self.root])  # the snapshot before the run only
        self.assertFalse(self.marker.exists())
        self.assertIsInstance(caught.exception, LLMToolError)


def delegate_task(route):
    """A PM-responded Task of project ``alpha`` with no Developer yet."""
    return {
        'schema_version': 2, 'task_id': TASK_ID, 'run_id': RUN_ID,
        'state': 'PM_RESPONDED', 'response': 'PM response', 'request': 'request',
        'task_binding': {'contract_digest': CONTRACT_DIGEST},
        'pm_assignment': {'route': route, 'risk': 'LOW', 'goal': 'goal',
                          'acceptance': ['a.txt is changed']},
        'developer': None, 'completion': None, 'project_id': PROJECT,
    }


class _DelegateStore(_Store):
    """The TaskStore surface a Developer start and run use."""

    def task_ids(self):
        return [TASK_ID]

    def d6_bind_compare_and_update(self, task_id, *, executor_task_id, expected, **updates):
        return self.compare_and_update(task_id, expected=expected, **updates)

    def prepare_direct_dispatch(self, task_id, *, expected_developer, developer):
        return self.compare_and_update(task_id, expected={'developer': expected_developer},
                                       developer=dict(developer, dispatch_boundary='PREPARED'))

    def authorize_direct_spawn(self, task_id, *, expected_developer):
        return self.compare_and_update(
            task_id, expected={'developer': expected_developer},
            developer=dict(expected_developer, dispatch_boundary='STARTING'))

    def record_opencode_launch(self, task_id, **_launch):
        return self.get(task_id)

    def record_codex_launch(self, task_id, **_launch):
        return self.get(task_id)


class _DeveloperCase(_Case):
    """A project Task started in the fixture worktree, with its registration."""

    def setUp(self):
        super().setUp()
        self.registration = SimpleNamespace(
            task_id=EXECUTOR, root=self.root, common_dir=self.common_dir,
            branch='main', source_sha=self.head, result_sha=self.head,
            trusted_agent_id='opencode-developer', session_ref='session-ref',
            native_session_id=None, project_id=PROJECT,
            llmtool_environment='NONE_PROJECT_WORKTREE', env2_pass_marker=None,
            env2_approved_tooling_sha=None)
        self.snapshot = SimpleNamespace(root=self.root, common_dir=self.common_dir,
                                        branch='main', head=self.head, clean=True)
        # Every helper Git read in the worktree is recorded; each still runs
        # for real, so a read past a planted filter would write the marker.
        self.reads = []
        real_snapshot = task_completion.collect_git_snapshot

        def recorded_snapshot(root):
            self.reads.append(root)
            return real_snapshot(root)
        self.patch(task_completion, 'collect_git_snapshot', side_effect=recorded_snapshot)
        self.patch(task_completion, 'bind_executor_task',
                   return_value=(self.registration, self.snapshot))
        self.patch(cli, '_delegate_chain_gate',
                   side_effect=lambda _args, _store, _binding, claim: claim())
        self.patch(cli, '_remote_receipt_test_policy', return_value='LOCAL')
        self.patch(cli, '_direct_result_callback',
                   return_value={'state': 'WAITING_EXECUTOR', 'evidence': {}})
        self.patch(cli, '_dispatch_quota_basis', return_value=None)
        self.patch(cli, '_task_view', return_value={})
        self.patch(cli, '_print')

    def args(self, route):
        return Namespace(
            task_id=TASK_ID, provider=route, mode='direct', background=False,
            executor_task=EXECUTOR, cwd=self.root, selection_source='PM',
            acceptance=['a.txt is changed'], read_path=['a.txt'], write_path=['a.txt'],
            egress_basis='Approved bounded fixture.', context_stdin=False,
            repair_packet=None, reassign_from=None, timeout=None)

    def assert_refused_after_run(self, store):
        developer = store.record['developer']
        self.assertEqual((developer['state'], developer['error_code']),
                         ('DEVELOPER_OUTCOME_UNKNOWN', project_git_runner.SETTING_REFUSED))
        self.assertEqual(self.reads, [])
        self.assertFalse(self.marker.exists())


class StartBindingTests(_DeveloperCase):
    """F1 (row S4): the check runs before the start binding's first Git read."""

    def test_clean_filter_refuses_the_start_binding_before_any_git(self):
        self.plant_clean_filter()
        read = self.patch(task_completion, 'read_d6_registration',
                          return_value=self.registration)
        with self.assertRaises(LLMToolError) as caught:
            cli._delegate_d6_binding(self.args('codex'), task_project=PROJECT)
        self.assertEqual(caught.exception.code, project_git_runner.SETTING_REFUSED)
        self.assertIs(caught.exception.prelaunch_refusal, True)
        # The registration came from the root's .git folder, by a file read.
        read.assert_called_once_with(EXECUTOR, self.common_dir)
        self.assertEqual(self.reads, [])
        self.assertFalse(self.marker.exists())
        # A Developer start passes the Task's project and keeps the code.
        store = _DelegateStore(delegate_task('codex'))
        with self.assertRaises(LLMToolError) as caught:
            cli.run_task_codex_delegate(self.args('codex'), store=store)
        self.assertEqual(caught.exception.code, project_git_runner.SETTING_REFUSED)
        self.assertIsNone(store.record['developer'])
        self.assertEqual(self.reads, [])
        self.assertFalse(self.marker.exists())

    def test_own_task_binding_reads_no_pointer_as_on_main(self):
        self.patch(cli, '_git_pointer_common_dir',
                   side_effect=AssertionError('pointer read'))
        self.patch(cli, '_project_worktree_check', side_effect=AssertionError('check run'))
        self.assertEqual(cli._binding_project({'project_id': None}), {})
        self.assertEqual(cli._delegate_d6_binding(self.args('codex')),
                         (self.registration, self.snapshot))
        self.assertEqual(self.reads, [self.root])


class StartBindingCallerTests(_DeveloperCase):
    """Security v91 F1: no caller of the start binding can skip the check."""

    def setUp(self):
        super().setUp()
        self.plant_clean_filter()
        self.patch(task_completion, 'read_d6_registration', return_value=self.registration)

    def assert_refused(self, call):
        with self.assertRaises(LLMToolError) as caught:
            call()
        self.assertEqual(caught.exception.code, project_git_runner.SETTING_REFUSED)
        self.assertEqual(self.reads, [])
        self.assertFalse(self.marker.exists())

    def test_run_task_delegate_home_llm_and_opencode_refuse_before_any_git(self):
        self.patch(cli, '_check_delegate_repair_cap',
                   side_effect=AssertionError('repair cap reached'))
        self.patch(cli, 'run_task_gw_agent_delegate',
                   side_effect=AssertionError('route delegate reached'))
        self.patch(cli, 'run_task_opencode_delegate',
                   side_effect=AssertionError('route delegate reached'))
        for route, mode in (('gw-agent', 'direct'), ('opencode', 'proposal')):
            with self.subTest(route=route):
                args = self.args(route)
                args.mode = mode
                store = _DelegateStore(delegate_task(route))
                self.assert_refused(lambda: cli.run_task_delegate(args, store=store))
                self.assertIsNone(store.record['developer'])

    def test_repair_cap_paths_refuse_before_any_git(self):
        args = self.args('codex')
        store = _DelegateStore(delegate_task('codex'))
        self.assert_refused(lambda: cli._d6_unchanged_probe(args, None, store)(SOURCE_SHA))
        self.assert_refused(lambda: cli._formal_pass_at_repair_head(
            args, store, None, TASK_ID))
        # A Task that cannot be read still binds as its record's project.
        self.assert_refused(lambda: cli._d6_unchanged_probe(args, None, None)(SOURCE_SHA))
        self.assert_refused(lambda: cli._delegate_d6_binding(
            args, **cli._store_binding_project(args, None)))

    def test_every_start_binding_call_passes_the_task_project(self):
        tree = ast.parse(inspect.getsource(cli))
        passers = {'_binding_project', '_store_binding_project'}
        calls = [node for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and
                 node.func.id == '_delegate_d6_binding']
        self.assertGreaterEqual(len(calls), 13)
        for node in calls:
            with self.subTest(line=node.lineno):
                passed = [keyword for keyword in node.keywords
                          if keyword.arg == 'task_project' or (
                              keyword.arg is None and
                              isinstance(keyword.value, ast.Call) and
                              isinstance(keyword.value.func, ast.Name) and
                              keyword.value.func.id in passers)]
                self.assertEqual(len(passed), 1)


class _GuardPassed(Exception):
    """Raised by the step after the other-route guard: the guard went on."""


class UnreadableRegistrationTests(_DeveloperCase):
    """Security v92 F1: an unreadable registration fails closed before any Git."""

    FAILURES = (
        ('missing', FileNotFoundError('registration absent')),
        ('unreadable', PermissionError('registration unreadable')),
        ('invalid', LLMToolError('registration invalid')),
    )

    def setUp(self):
        super().setUp()
        # llmtool's own repository is another checkout, so the fixture root
        # is not shown to be an own worktree.
        own = self.base / 'own'
        (own / '.git').mkdir(parents=True)
        self.patch(cli, 'load_own_repository_trust',
                   return_value=SimpleNamespace(canonical_root=str(own)))
        self.patch(cli, '_check_delegate_repair_cap',
                   side_effect=AssertionError('repair cap reached'))
        self.patch(cli, 'run_task_gw_agent_delegate',
                   side_effect=AssertionError('route delegate reached'))
        self.patch(cli, 'run_task_opencode_delegate',
                   side_effect=AssertionError('route delegate reached'))

    def delegate(self, route, store):
        args = self.args(route)
        args.mode = 'direct' if route == 'gw-agent' else 'proposal'
        return cli.run_task_delegate(args, store=store)

    def assert_refused(self, call):
        with self.assertRaises(LLMToolError) as caught:
            call()
        self.assertEqual(caught.exception.code, 'D6_SOURCE_BINDING_MISMATCH')
        self.assertEqual(self.reads, [])
        self.assertFalse(self.marker.exists())

    def test_home_llm_and_opencode_refuse_before_any_git(self):
        self.plant_clean_filter()
        unreadable_task = _DelegateStore(delegate_task('opencode'))
        unreadable_task.get = lambda _task_id: (_ for _ in ()).throw(OSError('no Task'))
        for name, failure in self.FAILURES:
            self.patch(task_completion, 'read_d6_registration', side_effect=failure)
            for route in ('gw-agent', 'opencode'):
                with self.subTest(registration=name, route=route):
                    store = _DelegateStore(delegate_task(route))
                    self.assert_refused(lambda: self.delegate(route, store))
                    self.assertIsNone(store.record['developer'])
                    # The guard of a Task that cannot be read refuses too.
                    self.assert_refused(lambda: cli._refuse_other_route_session_for_dispatch(
                        self.args(route), route, unreadable_task))

    def test_own_task_dispatch_binds_as_on_main(self):
        self.patch(cli, '_git_pointer_common_dir',
                   side_effect=AssertionError('pointer read'))
        self.patch(cli, '_project_worktree_check', side_effect=AssertionError('check run'))
        self.patch(task_completion, 'read_d6_registration',
                   side_effect=AssertionError('registration read'))
        refused = self.patch(cli, '_refuse_other_route_d6_session')
        self.patch(cli, '_check_delegate_repair_cap', side_effect=_GuardPassed)
        for route in ('gw-agent', 'opencode'):
            with self.subTest(route=route):
                self.reads.clear()
                task = delegate_task(route)
                del task['project_id']
                with self.assertRaises(_GuardPassed):  # the step after the guard
                    self.delegate(route, _DelegateStore(task))
                self.assertEqual(self.reads, [self.root])
                refused.assert_called_with(self.registration, route)

    def test_unreadable_record_of_an_own_worktree_goes_on_as_on_main(self):
        self.patch(cli, 'load_own_repository_trust',
                   return_value=SimpleNamespace(canonical_root=self.root))
        self.patch(task_completion, 'read_d6_registration',
                   side_effect=FileNotFoundError('registration absent'))
        self.assertEqual(cli._delegate_d6_binding(
            self.args('opencode'), task_project=cli._PROJECT_FROM_RECORD),
            (self.registration, self.snapshot))
        self.assertEqual(self.reads, [self.root])


class AfterRunTests(_DeveloperCase):
    """F2 (rows S7, S10): the check runs after the run, before the first Git read."""

    def test_opencode_setting_written_during_the_run_refuses(self):
        def developer_run(**_kwargs):
            self.plant_clean_filter()
            return opencode_direct_developer.DirectResult(
                0, 'ses_Abc123', 'Updated.', None, 'UNKNOWN', 'a' * 64, 10,
                'CONFIRMED', 'opencode v2.0.32', 10, 1, 'b' * 64)
        selection = SimpleNamespace(
            error=None, entries=(), overflow_to_local=False, first=None,
            result=lambda: (cli.OPENCODE_ROUTE_MAC, None, None, False, False),
            in_run_tests=lambda: False)
        self.patch(cli.developer_place_selection, 'select', return_value=selection)
        self.patch(cli.developer_place_selection, 'record', return_value=None)
        self.patch(cli.test_request_offer, 'advertise', return_value=False)
        self.patch(cli, '_delegate_timeout', return_value=60)
        self.patch(cli, '_direct_reassignment_plan', return_value=None)
        self.patch(cli, '_validate_delegate_workflow_grants', return_value=None)
        self.patch(cli, '_opencode_developer_prompt', return_value='prompt')
        self.patch(cli, '_opencode_developer_profile', return_value=('opencode/model', 12))
        self.patch(cli, '_developer_card_prefix', return_value=('', 'c' * 64))
        self.patch(cli, '_record_skill_delivery', return_value=None)
        self.patch(cli.opencode_direct_developer, 'run', side_effect=developer_run)
        store = _DelegateStore(delegate_task('opencode'))
        self.assertEqual(cli.run_task_opencode_delegate(
            self.args('opencode'), store=store,
            d6_binding=(self.registration, self.snapshot)), 1)
        self.assert_refused_after_run(store)

    def run_codex(self, outcome):
        def place_run(_request, _executor):
            self.plant_clean_filter()  # the Codex process, before it ends
            return outcome
        self.patch(cli, '_codex_developer_profile',
                   return_value=({'model': 'codex-model'}, 'high'))
        self.patch(cli, 'codex_direct_timeout', return_value=60)
        self.patch(cli, '_codex_direct_prompt', return_value='prompt')
        self.patch(cli, '_ignored_file_fingerprints', return_value={})
        self.patch(cli, '_bind_codex_native_session',
                   side_effect=AssertionError('session bound'))
        self.patch(cli, '_codex_timeout_outcome',
                   side_effect=AssertionError('timeout diff read'))
        self.patch(place_run_module, 'run', side_effect=place_run)
        store = _DelegateStore(delegate_task('codex'))
        self.assertEqual(cli.run_task_codex_delegate(
            self.args('codex'), store=store,
            d6_binding=(self.registration, self.snapshot)), 1)
        self.assert_refused_after_run(store)

    def test_codex_setting_written_during_the_run_refuses(self):
        result = codex_direct_developer.DirectResult(
            status='DONE', summary='Changed a.txt.', tests=(), self_review='Reviewed.',
            blocked_reason=None, exit_code=0,
            thread_id='12345678-1234-4234-8234-123456789abc',
            stdout_sha256='b' * 64, elapsed_ms=10, cleanup_status='CONFIRMED', usage=None)
        self.run_codex({'error': None, 'ok': True, 'output': result})

    def test_codex_recovery_path_refuses_before_its_read(self):
        error = codex_direct_developer.DirectCodexError(
            'CODEX_FINAL_JSON_INVALID', attempted=True, process_exit_code=0,
            stdout_sha256='b' * 64, elapsed_ms=10, cleanup_status='CONFIRMED',
            native_session_id='12345678-1234-4234-8234-123456789abc')
        self.run_codex({'error': error, 'ok': False})


class TextApplyCheckTests(_DeveloperCase):
    """F3 (row S11): the apply check runs the check before its first Git read."""

    def test_apply_check_refuses_with_the_runner_code_and_starts_no_git(self):
        self.plant_clean_filter()
        git = self.patch(task_completion, '_git', side_effect=AssertionError('Git read'))
        with self.assertRaises(LLMToolError) as caught:
            cli._text_developer_apply_check(
                self.root, self.head, 'diff\n',
                worktree_check=lambda: cli._project_worktree_check(
                    self.registration, PROJECT))
        self.assertEqual(caught.exception.completion_code,
                         project_git_runner.SETTING_REFUSED)
        git.assert_not_called()
        self.assertFalse(self.marker.exists())


class _SessionSite:
    """A stand-in gw-agent session call site: a first run, no repair."""

    is_repair = False

    def __init__(self, *_args, **_kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def route_fields(self):
        return {}


class HomeLlmFailureTests(_DeveloperCase):
    """Debug pr-4520 G1-G4: every home LLM failure after the launch checks first.

    The run writes the clean filter setting; each failure path must run the
    project worktree check before the partial settle, skip the settle on its
    refusal and record the check's code, with no Git in the worktree.
    """

    def setUp(self):
        super().setUp()
        self.patch(cli.worker_availability, 'gw_agent_refusal', return_value=None)
        self.patch(cli.worker_availability, 'record_gw_agent_failure', return_value=None)
        self.patch(cli.worker_dispatch, 'authorize_dispatch', return_value=None)
        self.patch(cli, '_delegate_d6_binding',
                   return_value=(self.registration, self.snapshot))
        self.patch(cli, '_assignment_paths', return_value=(['a.txt'], ['a.txt']))
        self.patch(cli, '_validate_delegate_workflow_grants', return_value=None)
        self.patch(cli, '_gw_agent_endpoint', return_value=(
            {'type': 'openai-compatible', 'model': 'home-model',
             'base_url': 'https://home.example'}, {'max_tokens': 4096}))
        self.patch(cli, 'installed_gateway_stale', return_value=False)
        self.patch(cli, '_gw_agent_developer_profile', return_value=('home-model', 'low'))
        self.patch(cli, '_gw_agent_command_decision', return_value=None)
        self.patch(cli.skill_ledger, 'record_not_delivered', return_value=None)
        self.patch(cli, 'GwAgentRoute',
                   return_value=SimpleNamespace(validate_profile=lambda *_a: None))
        self.patch(cli, 'for_platform', return_value=None)
        self.patch(cli.gw_agent_callsite, 'SessionCallSite', _SessionSite)
        self.settles = []
        self.patch(cli.gw_agent_partial_restore, 'settle',
                   side_effect=lambda *_a, **kwargs: self.settles.append(kwargs))

    def delegate(self, failure, *, plant=True):
        """Start the home LLM run; it writes the setting, then ``failure`` ends it."""
        def local_route(_name, route, request, *, run_route, on_launch, **_kwargs):
            on_launch()  # the launch boundary: the settle step is armed
            if plant:
                self.plant_clean_filter()  # the run writes the setting
            return run_route(route, request)

        def route_runner(route, _request, *, worktree_check=None, **_kwargs):
            if failure == 'post-run':
                route_base._worktree_check(route, worktree_check)
                raise AssertionError('the post-run check passed')
            if failure == 'fault':
                raise ValueError('fault')
            if failure == 'interruption':
                raise KeyboardInterrupt
            raise route_base.RouteError(failure)

        self.patch(cli, '_run_local_developer_route', side_effect=local_route)
        args = self.args('gw-agent')
        args.data_class = 'PUBLIC_REPO'
        store = _DelegateStore(delegate_task('gw-agent'))
        store.root = str(self.base / 'store')
        if failure == 'interruption':
            with self.assertRaises(KeyboardInterrupt):
                cli.run_task_gw_agent_delegate(args, store=store, route_runner=route_runner)
        else:
            self.assertEqual(cli.run_task_gw_agent_delegate(
                args, store=store, route_runner=route_runner), 1)
        return store.record['developer']

    def assert_refused(self, failure, cause):
        developer = self.delegate(failure)
        self.assertEqual((developer['state'], developer['error_code']),
                         ('DEVELOPER_OUTCOME_UNKNOWN', project_git_runner.SETTING_REFUSED))
        self.assertEqual(developer.get('error_cause'), cause)
        self.assertEqual(self.settles, [])  # no settle, restore or diff
        self.assertEqual(self.reads, [])
        self.assertFalse(self.marker.exists())

    def test_control_a_failure_with_no_setting_settles_as_before(self):
        developer = self.delegate('GW_AGENT_TIMEOUT', plant=False)
        self.assertEqual(developer['error_code'], 'DEVELOPER_GW_AGENT_TIMEOUT')
        self.assertEqual(len(self.settles), 1)

    def test_post_run_refusal_keeps_its_code_and_skips_the_settle(self):
        self.assert_refused('post-run', None)

    def test_timeout_checks_before_the_settle(self):
        self.assert_refused('GW_AGENT_TIMEOUT', 'DEVELOPER_GW_AGENT_TIMEOUT')

    def test_runner_failure_checks_before_the_settle(self):
        self.assert_refused('GW_AGENT_RUNNER_FAILED', 'DEVELOPER_GW_AGENT_RUNNER_FAILED')

    def test_collect_failure_checks_before_the_settle(self):
        self.assert_refused('GW_AGENT_COLLECT_FAILED', 'DEVELOPER_GW_AGENT_COLLECT_FAILED')

    def test_output_too_large_checks_before_the_settle(self):
        self.assert_refused('ROUTE_OUTPUT_TOO_LARGE', 'DEVELOPER_ROUTE_OUTPUT_TOO_LARGE')

    def test_fault_checks_before_the_settle(self):
        self.assert_refused('fault', 'DEVELOPER_RESULT_UNKNOWN')

    def test_interruption_checks_before_the_settle(self):
        self.assert_refused('interruption', 'DEVELOPER_INTERRUPTED')


class CodexDirectRunCheckTests(_Case):
    """Debug pr-4520 G5: the Codex run checks before its own change scan."""

    def run_codex(self, **kwargs):
        # A test-owned stand-in for the Codex CLI: it reads its prompt, names
        # a thread and ends with no final message, so the run's change scan
        # would follow. The setting is written while the process runs.
        program = self.base / 'codex'
        program.write_text(
            '#!/bin/sh\ncat > /dev/null\n'
            'printf \'%s\\n\' \'{"type":"thread.started",'
            '"thread_id":"12345678-1234-4234-8234-123456789abc"}\'\n',
            encoding='utf-8')
        program.chmod(0o755)
        self.patch(codex_direct_developer.shutil, 'which', return_value=str(program))
        self.patch(codex_direct_developer.worker_dispatch, 'authorize_dispatch',
                   return_value=None)
        with self.assertRaises(codex_direct_developer.DirectCodexError) as caught:
            codex_direct_developer.run(
                root=self.root, prompt='prompt', model='codex-model',
                reasoning_effort='high', dispatch_store=None, dispatch_task_id=TASK_ID,
                launch_callback=lambda *_a: self.plant_clean_filter(), timeout=60,
                **kwargs)
        return caught.exception

    def test_control_the_change_scan_starts_the_clean_filter(self):
        error = self.run_codex()
        self.assertTrue(error.attempted)
        self.assertTrue(self.marker.exists())

    def test_check_after_the_run_refuses_before_the_change_scan(self):
        checks = []

        def worktree_check():
            checks.append(self.marker.exists())
            cli._project_worktree_check(self.registration, PROJECT)
        error = self.run_codex(worktree_check=worktree_check)
        self.assertEqual(error.direct_codex_code, project_git_runner.SETTING_REFUSED)
        self.assertEqual((error.attempted, error.process_exit_code), (True, 0))
        self.assertEqual(checks, [False])
        self.assertFalse(self.marker.exists())


class RemoteClaudeProjectTests(_DeveloperCase):
    """Debug pr-4520 G6-G8: a project Task is refused on a remote Claude host."""

    def setUp(self):
        super().setUp()
        self.plant_clean_filter()
        self.patch(cli, '_delegate_timeout', return_value=60)
        self.patch(cli, 'load_route_config', return_value={'routes': {'claude': {}}})
        self.patch(cli, '_claude_developer_profile',
                   return_value=SimpleNamespace(account=None))
        self.select = self.patch(cli.developer_place_selection, 'select',
                                 return_value=SimpleNamespace(
                                     entries=({'executable': '/remote/claude'},),
                                     error=None))
        self.git = self.patch(task_completion, '_git', side_effect=AssertionError('Git'))
        self.repair_cap = self.patch(cli, '_check_delegate_repair_cap',
                                     side_effect=AssertionError('repair cap reached'))

    def test_project_task_is_refused_before_any_git(self):
        # The refusal is its own step, before the repair-cap check.
        self.patch(cli, '_delegate_d6_binding', side_effect=AssertionError('binding'))
        for entry in ('delegate', 'claude'):
            with self.subTest(entry=entry):
                store = _DelegateStore(delegate_task('claude'))
                args = self.args('claude')
                with self.assertRaises(LLMToolError) as caught:
                    if entry == 'delegate':
                        cli.run_task_delegate(args, store=store)
                    else:
                        cli.run_task_claude_delegate(args, store=store)
                self.assertEqual(caught.exception.code,
                                 cli.PROJECT_DEVELOPER_ROUTE_UNSUPPORTED)
                self.assertIs(caught.exception.prelaunch_refusal, True)
                self.assertIsNone(store.record['developer'])
        self.git.assert_not_called()
        self.repair_cap.assert_not_called()
        self.assertEqual(self.reads, [])
        self.assertFalse(self.marker.exists())

    def test_own_task_on_a_remote_host_goes_on_as_on_main(self):
        self.patch(cli, '_delegate_d6_binding', side_effect=_GuardPassed)
        task = delegate_task('claude')
        del task['project_id']
        with self.assertRaises(_GuardPassed):  # the start binding, as on main
            cli.run_task_claude_delegate(self.args('claude'), store=_DelegateStore(task))
        self.select.assert_not_called()
        # The delegate entry goes on to the repair-cap check, called as on main.
        self.repair_cap.side_effect = _GuardPassed
        args = self.args('claude')
        store = _DelegateStore(task)
        with self.assertRaises(_GuardPassed):
            cli.run_task_delegate(args, store=store)
        self.repair_cap.assert_called_once_with(args, store)

    def test_no_remote_host_reads_no_task_before_the_repair_cap(self):
        self.select.return_value = SimpleNamespace(entries=(), error=None)
        self.repair_cap.side_effect = _GuardPassed
        store = _DelegateStore(delegate_task('claude'))
        store.get = lambda _task_id: self.fail('Task read before the repair cap')
        args = self.args('claude')
        with self.assertRaises(_GuardPassed):
            cli.run_task_delegate(args, store=store)
        self.repair_cap.assert_called_once_with(args, store)


if __name__ == '__main__':
    unittest.main()
