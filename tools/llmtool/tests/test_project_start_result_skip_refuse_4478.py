"""#4478: piece 1 (skip and refuse) of the #2793 note on programs started in a
project worktree from Developer start to task complete.

Pinned (note project-worktree-git-start-result-2793.md, sections 3 to 5):
- P1a rows S1 to S3: the read scope advice starts no Git for a project Task;
  the COMPANION_READ gate is unchanged.
- P1b rows T4, C1 and C6: project mode never fetches main from origin, and a
  head that needs the missing commit still stops with MAIN_PIN_COMMIT_MISSING.
- P1c rows T2 and C5: the test step refuses with PROJECT_TESTS_NOT_WIRED
  before any process, and the result waits for the executor.
- P1d own mode keeps main's argument lists, environment and working directory.
- P1e a Task and registration that disagree refuse before any Git.
- Advisor spec changes 1 and 2: an unreadable registration stops taking a
  result and task complete on its refusal before any Git or program start.

Each project-mode test has a control: a test-owned marker program that only
creates a marker file shows that the unprotected call would have started it.
No test reaches the network; the remote is a local bare repository.
"""

import contextlib
import copy
import io
import os
import subprocess
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import source_freshness
from llmtool import task_completion
from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError


TASK_ID = '1' * 32
RUN_ID = '2' * 32
CONTRACT_DIGEST = '4' * 64
SOURCE_SHA = 'a' * 40
MAIN_SHA = 'e' * 40
EXECUTOR = 'executor-1'
COMMON_DIR = '/repo/.git'
MARKER_TEST = 'tools/llmtool/tests/test_marker.py'
PROJECT_RECORD = SimpleNamespace(project_id='alpha',
                                 llmtool_environment='NONE_PROJECT_WORKTREE')
OWN_RECORD = SimpleNamespace(project_id=None, llmtool_environment=None)


def marker_program(path, marker):
    """A test-owned program that only creates the marker file."""
    path.write_text(f'#!/bin/sh\n: > "{marker}"\nexit 0\n', encoding='utf-8')
    path.chmod(0o755)


def fixture_git(cwd, *args):
    env = {'PATH': '/usr/bin:/bin', 'HOME': str(cwd), 'LC_ALL': 'C',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
           'GIT_AUTHOR_NAME': 'fixture', 'GIT_AUTHOR_EMAIL': 'fixture@invalid',
           'GIT_COMMITTER_NAME': 'fixture', 'GIT_COMMITTER_EMAIL': 'fixture@invalid'}
    return subprocess.run(['/usr/bin/git', *args], cwd=str(cwd), env=env, check=True,
                          stdin=subprocess.DEVNULL, capture_output=True,
                          text=True).stdout.strip()


def main_pin(sha=MAIN_SHA):
    return {'repository': 'example-owner/example-repo', 'ref': 'refs/heads/main',
            'sha': sha, 'provenance': 'AUTHENTICATED_TRUSTED_SLUG_GITHUB_REF',
            'task_id': TASK_ID, 'run_id': RUN_ID, 'contract_digest': CONTRACT_DIGEST,
            'source_sha': SOURCE_SHA, 'verified_result_heads': []}


class _Store:
    """The small TaskStore surface these steps use."""

    def __init__(self, record):
        self.record = copy.deepcopy(record)
        self.advice = []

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

    def append_read_scope_advice(self, task_id, entry):
        self.advice.append(entry)


def task_record(*, project_id=None, root='/repo/task', direct=False):
    admission = {
        'task_id': TASK_ID, 'run_id': RUN_ID, 'contract_digest': CONTRACT_DIGEST,
        'executor_task_id': EXECUTOR, 'executor_identity': 'opencode-developer',
        'executor_session_ref': 'session-ref', 'executor_native_session_id': None,
        'executor_native_session': 'UNKNOWN', 'execution_mode': 'DIRECT_D6',
        'root': root, 'common_dir': COMMON_DIR, 'branch': 'feature/task',
        'source_sha': SOURCE_SHA, 'result_head': None,
    }
    developer = {
        'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'opencode',
        'model': 'opencode-model', 'session_id': 'dev-' + '5' * 32,
        'source_sha': SOURCE_SHA, 'artifact': 'diff\n', 'artifact_sha256': 'f' * 64,
        'execution': {'status': 'SUCCEEDED', 'process_exit_code': 0,
                      'native_session_id': None, 'usage_source': 'UNKNOWN'},
        'read_paths': [MARKER_TEST], 'write_paths': ['tools/llmtool/llmtool/a.py'],
        'usage': None,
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


class _MarkerCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.marker = self.base / 'marker' / 'started'
        self.marker.parent.mkdir()

    def patch(self, *args, **kwargs):
        patcher = patch.object(*args, **kwargs)
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value


class ReadScopeAdviceTests(_MarkerCase):
    """P1a and P1d for rows S1 to S3: a marker `git` first on PATH."""

    def setUp(self):
        super().setUp()
        tools = self.base / 'bin'
        tools.mkdir()
        marker_program(tools / 'git', self.marker)
        self.root = self.base / 'project'
        self.root.mkdir()
        environment = patch.dict(os.environ, {
            'PATH': str(tools) + os.pathsep + os.environ.get('PATH', '')})
        environment.start()
        self.addCleanup(environment.stop)

    def args(self, **changes):
        values = dict(task_id=TASK_ID, cwd=str(self.root),
                      read_path=['tools/llmtool/llmtool/a.py'],
                      write_path=['tools/llmtool/llmtool/a.py'],
                      acceptance='Also see docs/other.md.', repair_packet=None,
                      reassign_from=None, provider=None, high_debug_task=None,
                      read_scope_reason='scope reason', read_scope_check=False)
        values.update(changes)
        return Namespace(**values)

    def dispatch(self, store, args):
        with contextlib.redirect_stderr(io.StringIO()):
            return cli._delegate_with_scope_advice(args, store, lambda: 'dispatched')

    def test_project_task_advice_starts_no_git_and_records_no_source(self):
        store = _Store(task_record(project_id='alpha'))
        self.assertEqual(self.dispatch(store, self.args()), 'dispatched')
        self.assertFalse(self.marker.exists())
        self.assertEqual(len(store.advice), 1)
        self.assertIsNone(store.advice[0]['source_sha'])

    def test_own_task_control_starts_the_marker_git(self):
        store = _Store(task_record())
        self.assertEqual(self.dispatch(store, self.args()), 'dispatched')
        self.assertTrue(self.marker.exists())

    def test_companion_gate_is_unchanged_for_a_project_task(self):
        args = self.args(write_path=['tools/llmtool/rules.json'])
        for project_id in ('alpha', None):
            with self.subTest(project_id=project_id):
                store = _Store(task_record(project_id=project_id))
                with self.assertRaises(LLMToolError) as caught:
                    self.dispatch(store, args)
                self.assertEqual(caught.exception.code, 'DELEGATE_COMPANION_READ_MISSING')
                self.assertEqual(store.advice, [])

    def test_own_task_git_argv_environment_and_directory_are_main(self):
        calls = []

        def run(argv, **kwargs):
            calls.append((list(argv), kwargs))
            stdout = SOURCE_SHA + '\n' if argv[1:] == ['rev-parse', 'HEAD'] else ''
            return subprocess.CompletedProcess(argv, 1, stdout=stdout, stderr='')

        store = _Store(task_record())
        with patch('subprocess.run', side_effect=run):
            self.dispatch(store, self.args())
        root = str(self.root)
        self.assertIn((['git', '-C', root, 'cat-file', '-e', 'HEAD:docs/other.md'],
                       {'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL,
                        'stderr': subprocess.DEVNULL, 'timeout': 10, 'check': False}),
                      calls)
        self.assertEqual(calls[-1], (['git', 'rev-parse', 'HEAD'], {
            'cwd': root, 'stdin': subprocess.DEVNULL, 'capture_output': True,
            'text': True, 'timeout': 10, 'check': False}))
        self.assertTrue(all(argv[0] == 'git' and 'env' not in kwargs
                            for argv, kwargs in calls))
        self.assertEqual(store.advice[0]['source_sha'], SOURCE_SHA)


class MainPinFetchTests(_MarkerCase):
    """P1b for rows T4, C1 and C6: a marker reference-transaction hook."""

    def setUp(self):
        super().setUp()
        seed = self.base / 'seed'
        seed.mkdir()
        fixture_git(seed, 'init', '-q')
        fixture_git(seed, 'symbolic-ref', 'HEAD', 'refs/heads/main')
        (seed / 'a.txt').write_text('one\n', encoding='utf-8')
        fixture_git(seed, 'add', 'a.txt')
        fixture_git(seed, 'commit', '-q', '-m', 'one')
        origin = self.base / 'origin.git'
        fixture_git(self.base, 'init', '-q', '--bare', str(origin))
        fixture_git(seed, 'push', '-q', str(origin), 'main')
        fixture_git(self.base, 'clone', '-q', '-b', 'main', str(origin), 'work')
        self.root = str(self.base / 'work')
        self.base_sha = fixture_git(self.root, 'rev-parse', 'HEAD')
        hooks = self.base / 'hooks'
        hooks.mkdir()
        marker_program(hooks / 'reference-transaction', self.marker)
        fixture_git(self.root, 'config', 'core.hooksPath', str(hooks))
        (seed / 'a.txt').write_text('two\n', encoding='utf-8')
        fixture_git(seed, 'commit', '-q', '-am', 'two')
        fixture_git(seed, 'push', '-q', str(origin), 'main')
        self.missing_sha = fixture_git(seed, 'rev-parse', 'HEAD')
        self.fetches = []

    def project_mode(self):
        """Record any fetch instead of starting it; the registration names a project."""
        self.patch(source_freshness, '_fetch_origin_main',
                   side_effect=lambda root: self.fetches.append(root))
        self.patch(task_completion, 'read_d6_registration', return_value=PROJECT_RECORD)
        # The piece 3 worktree check (pinned in test_project_result_settings_
        # gate_4478.py) is injected: this fixture's hook setting would refuse.
        self.patch(cli, '_project_worktree_check', return_value=None)

    def test_control_the_old_fetch_starts_the_marker_hook(self):
        self.assertFalse(task_completion._commit_present(self.root, self.missing_sha))
        self.assertTrue(source_freshness._fetch_origin_main(self.root))
        self.assertTrue(self.marker.exists())
        self.assertTrue(task_completion._commit_present(self.root, self.missing_sha))

    def test_direct_result_pin_does_not_fetch_in_project_mode(self):
        self.project_mode()
        record = task_record(project_id='alpha', root=self.root)
        self.patch(cli, '_capture_trusted_main_pin',
                   return_value=main_pin(self.missing_sha))
        pin = cli._direct_result_main_pin(record, record['developer'],
                                          record['completion']['evidence'])
        self.assertEqual(pin['sha'], self.missing_sha)
        self.assertEqual(self.fetches, [])
        self.assertFalse(self.marker.exists())

    def test_task_complete_does_not_fetch_and_still_stops_on_the_missing_commit(self):
        self.project_mode()
        store = _Store(task_record(project_id='alpha', root=self.root))
        self.patch(cli.skill_gate, 'check_completion', return_value=None)
        self.patch(task_completion, 'validate_task_binding', return_value=None)
        self.patch(cli, '_capture_trusted_main_pin',
                   return_value=main_pin(self.missing_sha))
        self.patch(cli, '_completion_repair_artifact_segments', return_value=None)
        self.patch(task_completion, 'collect_executor_result',
                   side_effect=lambda **kw: task_completion._require_trusted_base(
                       kw['expected_root'], kw['trusted_base_sha']))
        args = Namespace(task_id=TASK_ID, executor_task=EXECUTOR,
                         reviewer_task=None, pr=None)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.run_task_complete(args, store=store), 1)
        completion = store.record['completion']
        self.assertEqual(completion['state'], 'WAITING_EXECUTOR')
        self.assertEqual(completion['missing_gates'], ['MAIN_PIN_COMMIT_MISSING'])
        self.assertEqual(self.fetches, [])
        self.assertFalse(self.marker.exists())

    def test_result_head_admission_does_not_fetch_in_project_mode(self):
        self.project_mode()
        record = task_record(project_id='alpha', root=self.root)
        self.patch(task_completion, 'read_authenticated_main_sha',
                   return_value=self.missing_sha)
        self.patch(cli, '_continuation_repair_members', return_value=['member'])
        admitted = cli.result_head_admitted(
            record, _Store(record), record['completion']['evidence'],
            executor_task=EXECUTOR, root=self.root, recorded_head=self.base_sha,
            head=self.missing_sha)
        self.assertFalse(admitted)
        self.assertEqual(self.fetches, [])
        self.assertFalse(self.marker.exists())


class TestStepTests(_MarkerCase):
    """P1c, P1d and P1e for rows T2, C5, T4 and C1."""

    def setUp(self):
        super().setUp()
        self.root = self.base / 'project'
        (self.root / 'tools' / 'llmtool' / 'tests').mkdir(parents=True)
        (self.root / MARKER_TEST).write_text(
            f'from pathlib import Path\nPath({str(self.marker)!r}).write_text("x")\n',
            encoding='utf-8')
        self.test_calls = []
        self.main_calls = []
        self.patch(cli.skill_gate, 'check_completion', return_value=None)
        self.patch(task_completion, 'validate_task_binding', return_value=None)
        self.patch(cli, '_capture_trusted_main_pin', return_value=main_pin())
        self.patch(task_completion, 'ensure_main_commit',
                   side_effect=lambda *a: self.main_calls.append(a) or True)
        self.patch(task_completion, 'run_bounded_worktree_tests',
                   side_effect=self.unprotected_tests)
        self.patch(task_completion, 'run_bounded_tests',
                   side_effect=self.unprotected_tests)
        # The piece 3 worktree check is pinned in its own module; injected here.
        self.patch(cli, '_project_worktree_check', return_value=None)

    def unprotected_tests(self, **kwargs):
        """The old test step: it starts the project's test discovery."""
        self.test_calls.append(kwargs)
        with tempfile.TemporaryDirectory() as home:
            task_completion._run_registered_tests(
                kwargs['root'], SOURCE_SHA, [(MARKER_TEST, 'unittest')], home=home)
        return [{'path': MARKER_TEST, 'status': 'FAILED', 'exit_code': 1}]

    def registration(self, value):
        self.patch(task_completion, 'read_d6_registration', return_value=value)

    def direct_result(self, project_id):
        store = _Store(task_record(project_id=project_id, root=str(self.root),
                                   direct=True))
        self.collect = self.patch(
            task_completion, 'collect_executor_worktree_result',
            return_value={'source_sha': SOURCE_SHA, 'result_head': None,
                          'diff_sha256': 'b' * 64,
                          'changed_paths': ['tools/llmtool/llmtool/a.py'],
                          'root': str(self.root), 'common_dir': COMMON_DIR,
                          'branch': 'feature/task'})
        self.patch(cli, '_recollect_direct_worktree', return_value=None)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.run_task_direct_result_event(TASK_ID, EXECUTOR,
                                                              store=store), 1)
        return store.record['developer']['direct_result_callback']

    def complete(self, project_id):
        store = _Store(task_record(project_id=project_id, root=str(self.root)))
        self.patch(cli, '_completion_repair_artifact_segments', return_value=None)
        self.collect = self.patch(
            task_completion, 'collect_executor_result',
            return_value={'root': str(self.root), 'common_dir': COMMON_DIR,
                          'source_sha': SOURCE_SHA, 'result_head': 'c' * 40,
                          'changed_paths': ['tools/llmtool/llmtool/a.py']})
        args = Namespace(task_id=TASK_ID, executor_task=EXECUTOR,
                         reviewer_task=None, pr=None)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.run_task_complete(args, store=store), 1)
        return store.record['completion']

    def test_direct_result_refuses_the_test_step_in_project_mode(self):
        self.registration(PROJECT_RECORD)
        callback = self.direct_result('alpha')
        self.assertEqual(callback['state'], 'WAITING_EXECUTOR')
        self.assertEqual(callback['missing_gates'], ['PROJECT_TESTS_NOT_WIRED'])
        self.assertEqual(callback['evidence']['verification_state'], 'FAILED')
        self.assertNotIn('tests', callback['evidence'])
        self.assertEqual(self.test_calls, [])
        self.assertFalse(self.marker.exists())

    def test_direct_result_own_mode_control_runs_the_step_as_on_main(self):
        self.registration(OWN_RECORD)
        callback = self.direct_result(None)
        self.assertTrue(self.marker.exists())
        self.assertEqual(callback['missing_gates'], ['TEST_FAILED'])
        self.assertEqual(self.test_calls, [{
            'root': str(self.root), 'source_sha': SOURCE_SHA, 'diff_sha256': 'b' * 64,
            'changed_paths': ['tools/llmtool/llmtool/a.py'], 'read_paths': [MARKER_TEST],
            'write_paths': ['tools/llmtool/llmtool/a.py']}])
        self.assertEqual(self.main_calls, [(str(self.root), MAIN_SHA)])

    def test_task_complete_refuses_the_test_step_in_project_mode(self):
        self.registration(PROJECT_RECORD)
        completion = self.complete('alpha')
        self.assertEqual(completion['state'], 'WAITING_EXECUTOR')
        self.assertEqual(completion['missing_gates'], ['PROJECT_TESTS_NOT_WIRED'])
        self.assertNotIn('tests', completion['evidence'])
        self.assertEqual(self.test_calls, [])
        self.assertEqual(self.main_calls, [])
        self.assertFalse(self.marker.exists())

    def test_task_complete_own_mode_control_runs_the_step_as_on_main(self):
        self.registration(OWN_RECORD)
        completion = self.complete(None)
        self.assertTrue(self.marker.exists())
        self.assertEqual(completion['missing_gates'], ['TEST_FAILED'])
        self.assertEqual(self.test_calls, [{
            'root': str(self.root), 'source_sha': SOURCE_SHA, 'result_sha': 'c' * 40,
            'read_paths': [MARKER_TEST], 'write_paths': ['tools/llmtool/llmtool/a.py'],
            'trusted_base_sha': MAIN_SHA}])
        self.assertEqual(self.main_calls, [(str(self.root), MAIN_SHA)])

    def test_task_and_registration_that_disagree_refuse_before_any_git(self):
        cases = (('alpha', OWN_RECORD), (None, PROJECT_RECORD),
                 ('beta', PROJECT_RECORD))
        for project_id, record in cases:
            with self.subTest(project_id=project_id, record=record.project_id), \
                    patch('subprocess.Popen', side_effect=AssertionError('started')):
                self.registration(record)
                self.assertEqual(self.direct_result(project_id)['missing_gates'],
                                 ['D6_PROJECT_TASK_MISMATCH'])
                self.collect.assert_not_called()
                self.assertEqual(self.complete(project_id)['missing_gates'],
                                 ['D6_PROJECT_TASK_MISMATCH'])
                self.collect.assert_not_called()
                self.assertEqual(self.main_calls, [])
                self.assertEqual(self.test_calls, [])

    def test_project_mode_decision_is_one_sided(self):
        half = SimpleNamespace(project_id=None, llmtool_environment='NONE_PROJECT_WORKTREE')
        cases = ((None, OWN_RECORD, False), ('alpha', PROJECT_RECORD, True),
                 (None, half, True))
        for project_id, record, expected in cases:
            with self.subTest(project_id=project_id, record=record), \
                    patch.object(task_completion, 'read_d6_registration',
                                 side_effect=[record]):
                self.assertIs(cli._result_project_mode(
                    task_record(project_id=project_id), EXECUTOR, COMMON_DIR), expected)

    def test_unreadable_registration_never_chooses_own_mode(self):
        for project_id in ('alpha', None):
            refusal = LLMToolError('unreadable')
            refusal.completion_code = 'D6_REGISTRY_UNAVAILABLE'
            with self.subTest(project_id=project_id), \
                    patch.object(task_completion, 'read_d6_registration',
                                 side_effect=refusal), \
                    self.assertRaises(LLMToolError) as caught:
                cli._result_project_mode(task_record(project_id=project_id),
                                         EXECUTOR, COMMON_DIR)
            self.assertEqual(caught.exception.completion_code, 'D6_REGISTRY_UNAVAILABLE')

    def test_unreadable_registration_stops_before_any_program(self):
        """Spec changes 1 and 2: no Git and no test process, for either Task."""
        refusal = LLMToolError('unreadable')
        refusal.completion_code = 'D6_REGISTRY_UNAVAILABLE'
        self.patch(task_completion, 'read_d6_registration', side_effect=refusal)
        self.patch(task_completion, '_commit_present',
                   side_effect=AssertionError('Git started'))
        for project_id in ('alpha', None):
            with self.subTest(project_id=project_id), \
                    patch('subprocess.Popen', side_effect=AssertionError('started')):
                callback = self.direct_result(project_id)
                self.assertEqual(callback['missing_gates'], ['D6_REGISTRY_UNAVAILABLE'])
                self.assertEqual(callback['state'], 'WAITING_EXECUTOR')
                self.collect.assert_not_called()
                completion = self.complete(project_id)
                self.assertEqual(completion['missing_gates'], ['D6_REGISTRY_UNAVAILABLE'])
                self.assertEqual(completion['state'], 'WAITING_EXECUTOR')
                self.collect.assert_not_called()
                record = task_record(project_id=project_id, root=str(self.root))
                self.assertIsNotNone(cli._direct_result_main_pin(
                    record, record['developer'], record['completion']['evidence']))
                self.assertEqual(self.main_calls, [])
                self.assertEqual(self.test_calls, [])
        self.assertFalse(self.marker.exists())


if __name__ == '__main__':
    unittest.main()
