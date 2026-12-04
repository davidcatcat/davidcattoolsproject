"""#3347: a Git snapshot refusal keeps fixed, metadata-only failure detail."""

import unittest
from unittest import mock
from pathlib import Path
import subprocess
import tempfile

from llmtool import task_completion
from llmtool.developer_routes.base import (
    DeveloperRoute, RouteError, capture_snapshot, run_route,
)


class SnapshotFakeRoute(DeveloperRoute):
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
        return False


class SnapshotFakeBoundary:
    def prepare(self, root, write_paths, state_dirs=()):
        return ['/boundary'], 'a' * 64

    def verify(self, root, write_paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': 'a' * 64, 'probes': []}


class SnapshotRefusalDetailTests(unittest.TestCase):
    def setUp(self):
        self.route = SnapshotFakeRoute({})
        self.request = {'root': '.', 'model': 'fake-model', 'effort': 'low',
                        'expected_branch': 'task', 'expected_head': 'a' * 40,
                        'write_paths': ['out.txt'], 'executable': '/fake/cli',
                        'log_path': '/nonexistent/fake-log'}
        self.git = task_completion.GitSnapshot('/root', '/git', 'task', 'a' * 40, True)
        self.before = {'files': {'out.txt': (0o600, 'old')},
                       'git_state': {'head': 'a' * 40}}
        self.after = {'files': {'out.txt': (0o600, 'old')},
                      'git_state': {'head': 'a' * 40}}

    def _run(self, snapshots):
        snapshots = iter(snapshots)
        with mock.patch('llmtool.developer_routes.base.task_completion.collect_git_snapshot',
                        return_value=self.git):
            with mock.patch('llmtool.developer_routes.base._git_status_paths',
                            return_value=()):
                with self.assertRaises(RouteError) as caught:
                    run_route(self.route, self.request, gate=lambda: True,
                              runner=lambda *args: (0, b'output', b''),
                              boundary=SnapshotFakeBoundary(),
                              snapshot=mock.Mock(side_effect=snapshots))
        return caught.exception

    def test_post_run_failure_keeps_fixed_step_subcommand_status_and_inner_code(self):
        failure = task_completion.LLMToolError('synthetic refs race')
        failure.code = 'ROUTE_GIT_STATUS_INVALID'
        failure.git_subcommand = 'status'
        failure.git_exit_status = 128
        error = self._run((self.before, failure))
        self.assertEqual(error.code, 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
        self.assertEqual(error.facts, {
            'git_state_label': 'SNAPSHOT', 'snapshot_step': 'status',
            'git_subcommand': 'status', 'git_exit_status': 128,
            'inner_code': 'ROUTE_GIT_STATUS_INVALID'})
        self.assertNotIn('synthetic refs race', repr(error.facts))

    def test_non_llmtool_failure_records_one_fixed_generic_inner_code(self):
        class NonFrameworkFailure(Exception):
            pass

        cases = []
        for name in ('code', 'completion_code'):
            failure = NonFrameworkFailure('private snapshot detail')
            setattr(failure, name, 'FAKE_INNER_CODE')
            cases.append((name, failure))
        for facts in ({'inner_code': 'FAKE_NESTED_CODE'},
                      {'snapshot_step': 'refs', 'git_subcommand': 'status',
                       'git_exit_status': 128, 'inner_code': 'FAKE_NESTED_CODE'}):
            failure = NonFrameworkFailure('private snapshot detail')
            failure.facts = dict(facts)
            cases.append(('facts_' + '_'.join(sorted(facts)), failure))
        for label, failure in cases:
            with self.subTest(case=label):
                error = self._run((self.before, failure))
                self.assertEqual(error.code, 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
                self.assertEqual(error.facts, {
                    'git_state_label': 'SNAPSHOT', 'snapshot_step': 'tree_walk',
                    'inner_code': 'SNAPSHOT_READ_FAILED'})
                self.assertNotIn('private snapshot detail', repr(error.facts))
                self.assertNotIn('FAKE_', repr(error.facts))

    def test_non_llmtool_step_marker_keeps_the_generic_inner_code(self):
        failure = RuntimeError('private snapshot detail')
        failure.snapshot_step = 'refs'
        error = self._run((self.before, failure))
        self.assertEqual(error.facts, {
            'git_state_label': 'SNAPSHOT', 'snapshot_step': 'refs',
            'inner_code': 'SNAPSHOT_READ_FAILED'})
        self.assertNotIn('private snapshot detail', repr(error.facts))

    def test_non_llmtool_git_attributes_keep_metadata_but_not_its_code(self):
        failure = RuntimeError('private snapshot detail')
        failure.code = 'FAKE_INNER_CODE'
        failure.git_subcommand = 'rev-parse'
        failure.git_exit_status = 128
        error = self._run((self.before, failure))
        self.assertEqual(error.facts, {
            'git_state_label': 'SNAPSHOT', 'snapshot_step': 'git_identity',
            'git_subcommand': 'rev-parse', 'git_exit_status': 128,
            'inner_code': 'SNAPSHOT_READ_FAILED'})
        self.assertNotIn('private snapshot detail', repr(error.facts))
        self.assertNotIn('FAKE_', repr(error.facts))

    def test_llmtool_failure_keeps_bounded_nested_inner_code(self):
        failure = task_completion.LLMToolError('synthetic framework detail')
        failure.facts = {'inner_code': 'ROUTE_GIT_INSPECTION_FAILED'}
        error = self._run((self.before, failure))
        self.assertEqual(error.facts, {
            'git_state_label': 'SNAPSHOT', 'snapshot_step': 'tree_walk',
            'inner_code': 'ROUTE_GIT_INSPECTION_FAILED'})
        self.assertNotIn('synthetic framework detail', repr(error.facts))

    def test_route_error_keeps_its_bounded_inner_code(self):
        failure = RouteError('ROUTE_GIT_STATUS_INVALID')
        error = self._run((self.before, failure))
        self.assertEqual(error.facts, {
            'git_state_label': 'SNAPSHOT', 'snapshot_step': 'tree_walk',
            'inner_code': 'ROUTE_GIT_STATUS_INVALID'})

    def test_pre_run_git_read_failure_keeps_fixed_metadata(self):
        failure = task_completion.LLMToolError('synthetic identity read race')
        failure.completion_code = 'GIT_INSPECTION_FAILED'
        failure.git_subcommand = 'rev-parse'
        failure.git_exit_status = 128
        with mock.patch(
                'llmtool.developer_routes.base.task_completion.collect_git_snapshot',
                side_effect=failure):
            with self.assertRaises(RouteError) as caught:
                run_route(self.route, self.request, gate=lambda: True,
                          runner=lambda *args: self.fail('runner must not start'),
                          boundary=SnapshotFakeBoundary(),
                          snapshot=lambda root: self.before)
        error = caught.exception
        self.assertEqual(error.code, 'FAKE_D6_BINDING_INVALID')
        self.assertEqual(error.facts, {
            'snapshot_step': 'git_identity', 'git_subcommand': 'rev-parse',
            'git_exit_status': 128, 'inner_code': 'GIT_INSPECTION_FAILED'})
        self.assertNotIn('synthetic identity read race', repr(error.facts))

    def test_post_run_git_status_read_failure_keeps_fixed_metadata(self):
        failure = task_completion.LLMToolError('synthetic status read race')
        failure.completion_code = 'GIT_INSPECTION_FAILED'
        failure.git_subcommand = 'status'
        failure.git_exit_status = 1
        with mock.patch(
                'llmtool.developer_routes.base.task_completion.collect_git_snapshot',
                side_effect=(self.git, failure)):
            with mock.patch('llmtool.developer_routes.base._git_status_paths',
                            return_value=()):
                with self.assertRaises(RouteError) as caught:
                    run_route(self.route, self.request, gate=lambda: True,
                              runner=lambda *args: (0, b'output', b''),
                              boundary=SnapshotFakeBoundary(),
                              snapshot=mock.Mock(
                                  side_effect=(self.before, self.after)))
        error = caught.exception
        self.assertEqual(error.code, 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
        self.assertEqual(error.facts, {
            'git_state_label': 'SNAPSHOT', 'snapshot_step': 'status',
            'git_subcommand': 'status', 'git_exit_status': 1,
            'inner_code': 'GIT_INSPECTION_FAILED'})
        self.assertNotIn('synthetic status read race', repr(error.facts))

    def test_raw_refs_read_failure_infers_the_refs_step(self):
        failure = task_completion.LLMToolError('synthetic refs read race')
        failure.completion_code = 'GIT_INSPECTION_FAILED'
        failure.git_subcommand = 'for-each-ref'
        error = self._run((self.before, failure))
        self.assertEqual(error.code, 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
        self.assertEqual(error.facts, {
            'git_state_label': 'SNAPSHOT', 'snapshot_step': 'refs',
            'git_subcommand': 'for-each-ref',
            'inner_code': 'GIT_INSPECTION_FAILED'})
        self.assertNotIn('synthetic refs read race', repr(error.facts))

    def test_refs_read_race_records_refs_step_and_inner_code(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'repo'
            root.mkdir()
            subprocess.run(['/usr/bin/git', 'init', str(root)], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(['/usr/bin/git', '-C', str(root), 'config',
                            'user.name', 'Test'], check=True)
            subprocess.run(['/usr/bin/git', '-C', str(root), 'config',
                            'user.email', 'test@example.invalid'], check=True)
            (root / 'out.txt').write_text('before\n')
            subprocess.run(['/usr/bin/git', '-C', str(root), 'add', 'out.txt'],
                           check=True)
            subprocess.run(['/usr/bin/git', '-C', str(root), 'commit', '-m',
                            'initial'], check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
            branch = subprocess.check_output(
                ['/usr/bin/git', '-C', str(root), 'branch', '--show-current'],
                text=True).strip()
            head = subprocess.check_output(
                ['/usr/bin/git', '-C', str(root), 'rev-parse', 'HEAD'],
                text=True).strip()
            request = dict(self.request, root=str(root), expected_branch=branch,
                           expected_head=head)
            real_git = task_completion._git
            phase = {'after': False, 'failed': False}

            def racing_git(git_root, args, **kwargs):
                if (phase['after'] and args[0] == 'for-each-ref' and
                        not phase['failed']):
                    phase['failed'] = True
                    failure = task_completion.LLMToolError('synthetic refs race')
                    failure.completion_code = 'GIT_INSPECTION_FAILED'
                    failure.git_subcommand = 'for-each-ref'
                    failure.git_exit_status = 128
                    raise failure
                return real_git(git_root, args, **kwargs)

            def runner(*args):
                phase['after'] = True
                return 0, b'output', b''

            with mock.patch('llmtool.developer_routes.base.task_completion._git',
                            side_effect=racing_git):
                with self.assertRaises(RouteError) as caught:
                    run_route(self.route, request, gate=lambda: True, runner=runner,
                              boundary=SnapshotFakeBoundary(),
                              snapshot=capture_snapshot)
        error = caught.exception
        self.assertEqual(error.code, 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
        self.assertEqual(error.facts['git_state_label'], 'SNAPSHOT')
        self.assertEqual(error.facts['snapshot_step'], 'refs')
        self.assertEqual(error.facts['git_subcommand'], 'for-each-ref')
        self.assertEqual(error.facts['git_exit_status'], 128)
        self.assertEqual(error.facts['inner_code'], 'GIT_INSPECTION_FAILED')
        self.assertNotIn(str(root), repr(error.facts))
        self.assertNotIn('synthetic refs race', repr(error.facts))


if __name__ == '__main__':
    unittest.main()
