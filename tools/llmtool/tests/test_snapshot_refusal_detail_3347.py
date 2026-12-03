"""#3347: a Git snapshot refusal names the failed read, metadata only."""

import tempfile
import unittest
from unittest import mock

from llmtool import task_completion
from llmtool.developer_routes.base import (
    DeveloperRoute, RouteError, capture_snapshot, run_route,
)


class SnapshotRoute(DeveloperRoute):
    name = 'FAKE'
    worker_key = 'fake'
    family = 'test-family'

    def validate_profile(self, model, effort):
        return model, effort

    def build_argv(self, executable, request):
        return [executable, 'run']

    def build_env(self, tmpdir):
        return {'TMPDIR': tmpdir}

    def parse_output(self, stdout, stderr, log_text):
        return {'status': 'DONE', 'summary': 'ok', 'session_id': 'session_1234',
                'usage': {'total_tokens': 3}}

    def verified_model(self, log_text, requested):
        return requested

    def quota_exhausted(self, parsed, stderr):
        return False


class SnapshotBoundary:
    def prepare(self, root, write_paths, state_dirs=()):
        return ['/boundary'], 'a' * 64

    def verify(self, root, write_paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': 'a' * 64, 'probes': []}


def request(root):
    return {'root': str(root), 'model': 'fake-model', 'effort': 'low',
            'expected_branch': 'main', 'expected_head': 'a' * 40,
            'write_paths': ['out.txt'], 'executable': '/fake/cli'}


def snapshot_failure(inner_code, *, step=None, subcommand=None, exit_code=None,
                     message='synthetic read failure'):
    error = task_completion.LLMToolError(message)
    error.completion_code = inner_code
    if step is not None:
        error.snapshot_step = step
    if subcommand is not None:
        error.git_subcommand = subcommand
    if exit_code is not None:
        error.git_exit_code = exit_code
    return error


class SnapshotRefusalDetailTests(unittest.TestCase):
    def setUp(self):
        self.route = SnapshotRoute({})
        self.git = task_completion.GitSnapshot('/root', '/git', 'main', 'a' * 40, True)
        self.before = {'files': {}, 'git_state': {'head': 'a' * 40}}
        self.after = {'files': {}, 'git_state': {'head': 'a' * 40}}

    def test_refs_race_records_step_subcommand_exit_and_inner_code(self):
        with tempfile.TemporaryDirectory() as temp:
            error = snapshot_failure(
                'GIT_INSPECTION_FAILED', exit_code=128,
                message='fatal: refs/heads/private-name changed during the read')

            def git(root, args, *, limit=None, step=None, **kwargs):
                command = args[0]
                if command == 'branch':
                    return b'main'
                if command == 'rev-parse':
                    if '--git-dir' in args or '--git-common-dir' in args:
                        return b'/private/tmp/git-dir'
                    return b'a' * 40
                if command == 'for-each-ref':
                    raise error
                raise AssertionError('unexpected Git read')

            calls = []
            with mock.patch('llmtool.developer_routes.base.task_completion.collect_git_snapshot',
                            return_value=self.git):
                with mock.patch('llmtool.developer_routes.base.task_completion._git',
                                side_effect=git):
                    with self.assertRaises(RouteError) as caught:
                        run_route(self.route, request(temp), gate=lambda: True,
                                  runner=lambda *args: calls.append(args),
                                  boundary=SnapshotBoundary(),
                                  snapshot=capture_snapshot)

        refusal = caught.exception
        self.assertEqual(refusal.code, 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
        self.assertEqual(refusal.facts, {
            'git_state_label': 'SNAPSHOT',
            'snapshot_step': 'REFS',
            'git_subcommand': 'for-each-ref',
            'git_exit_code': 128,
            'inner_code': 'GIT_INSPECTION_FAILED',
        })
        self.assertEqual(calls, [])
        rendered = ' '.join((refusal.code, repr(refusal.facts), str(refusal)))
        self.assertNotIn('private-name', rendered)
        self.assertNotIn('/private/tmp', rendered)
        self.assertNotIn('fatal:', rendered)

    def test_malformed_refs_output_records_for_each_ref_parser_detail(self):
        with tempfile.TemporaryDirectory() as temp:
            def git(root, args, *, limit=None, step=None, **kwargs):
                command = args[0]
                if command == 'branch':
                    return b'main'
                if command == 'rev-parse':
                    if '--git-dir' in args or '--git-common-dir' in args:
                        return b'/private/tmp/git-dir'
                    return b'a' * 40
                if command == 'for-each-ref':
                    return b'malformed-ref-record'
                raise AssertionError('unexpected Git read')

            with mock.patch('llmtool.developer_routes.base.task_completion._git',
                            side_effect=git):
                with self.assertRaises(RouteError) as caught:
                    capture_snapshot(temp)

        refusal = caught.exception
        self.assertEqual(refusal.code, 'ROUTE_GIT_INSPECTION_FAILED')
        self.assertEqual(refusal.facts, {
            'snapshot_step': 'REFS',
            'git_subcommand': 'for-each-ref',
            'inner_code': 'EXCEPTION',
        })
        rendered = ' '.join((refusal.code, repr(refusal.facts), str(refusal)))
        self.assertNotIn('malformed-ref-record', rendered)
        self.assertNotIn('/private/tmp', rendered)

    def test_invalid_porcelain_record_records_status_parser_detail(self):
        cases = (
            ((b'??x\0',), False),
            ((b'', b'R  new.txt\0'), True),
        )
        for raws, runner_ran in cases:
            with self.subTest(raws=raws):
                calls = []
                snapshots = iter((self.before, self.after))

                def runner(*args):
                    calls.append(args)
                    return 0, b'ok', b''

                with mock.patch(
                        'llmtool.developer_routes.base.task_completion.collect_git_snapshot',
                        return_value=self.git):
                    with mock.patch(
                            'llmtool.developer_routes.base.task_completion._git',
                            side_effect=raws):
                        with self.assertRaises(RouteError) as caught:
                            run_route(self.route, request('.'), gate=lambda: True,
                                      runner=runner,
                                      boundary=SnapshotBoundary(),
                                      snapshot=lambda root: next(snapshots))
                self.assertEqual(caught.exception.code,
                                 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
                self.assertEqual(caught.exception.facts, {
                    'git_state_label': 'SNAPSHOT',
                    'snapshot_step': 'PORCELAIN_STATUS',
                    'git_subcommand': 'status',
                    'inner_code': 'ROUTE_GIT_STATUS_INVALID',
                })
                self.assertEqual(bool(calls), runner_ran)

    def test_post_runner_porcelain_status_failure_records_its_step(self):
        failure = snapshot_failure(
            'GIT_INSPECTION_TIMEOUT', step='PORCELAIN_STATUS',
            subcommand='status')
        snapshots = iter((self.before, self.after))
        with mock.patch('llmtool.developer_routes.base.task_completion.collect_git_snapshot',
                        return_value=self.git):
            with mock.patch('llmtool.developer_routes.base._git_status_paths',
                            side_effect=((), failure)):
                with self.assertRaises(RouteError) as caught:
                    run_route(self.route, request('.'), gate=lambda: True,
                              runner=lambda *args: (0, b'ok', b''),
                              boundary=SnapshotBoundary(),
                              snapshot=lambda root: next(snapshots))
        self.assertEqual(caught.exception.code, 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
        self.assertEqual(caught.exception.facts, {
            'git_state_label': 'SNAPSHOT',
            'snapshot_step': 'PORCELAIN_STATUS',
            'git_subcommand': 'status',
            'inner_code': 'GIT_INSPECTION_TIMEOUT',
        })

    def test_non_llmtool_failure_records_the_generic_inner_code(self):
        with mock.patch('llmtool.developer_routes.base.task_completion.collect_git_snapshot',
                        return_value=self.git):
            with self.assertRaises(RouteError) as caught:
                run_route(self.route, request('.'), gate=lambda: True,
                          runner=lambda *args: (0, b'ok', b''),
                          boundary=SnapshotBoundary(),
                          snapshot=mock.Mock(side_effect=OSError('private path')))
        self.assertEqual(caught.exception.code, 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
        self.assertEqual(caught.exception.facts, {
            'git_state_label': 'SNAPSHOT',
            'snapshot_step': 'GIT_IDENTITY',
            'inner_code': 'EXCEPTION',
        })

    def test_non_llmtool_code_attribute_cannot_set_the_inner_code(self):
        failure = OSError('private path')
        failure.code = 'PRIVATE_REF'
        with mock.patch('llmtool.developer_routes.base.task_completion.collect_git_snapshot',
                        return_value=self.git):
            with self.assertRaises(RouteError) as caught:
                run_route(self.route, request('.'), gate=lambda: True,
                          runner=lambda *args: (0, b'ok', b''),
                          boundary=SnapshotBoundary(),
                          snapshot=mock.Mock(side_effect=failure))
        self.assertEqual(caught.exception.code, 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
        self.assertEqual(caught.exception.facts, {
            'git_state_label': 'SNAPSHOT',
            'snapshot_step': 'GIT_IDENTITY',
            'inner_code': 'EXCEPTION',
        })

    def test_route_error_facts_are_rebuilt_with_valid_metadata(self):
        cases = (
            ({'snapshot_step': 'REFS', 'inner_code': '/private/path',
              'git_subcommand': 'for-each-ref --format=%(refname)',
              'git_exit_code': '128'}, 'ROUTE_GIT_INSPECTION_FAILED'),
            ({'snapshot_step': 'STATUS'}, 'ROUTE_GIT_INSPECTION_FAILED'),
        )
        for facts, inner_code in cases:
            with self.subTest(facts=facts):
                failure = RouteError('ROUTE_GIT_INSPECTION_FAILED', facts=facts)
                with mock.patch(
                        'llmtool.developer_routes.base.task_completion.collect_git_snapshot',
                        return_value=self.git):
                    with self.assertRaises(RouteError) as caught:
                        run_route(self.route, request('.'), gate=lambda: True,
                                  runner=lambda *args: (0, b'ok', b''),
                                  boundary=SnapshotBoundary(),
                                  snapshot=mock.Mock(side_effect=failure))
                self.assertEqual(caught.exception.code,
                                 'FAKE_GIT_STATE_CHANGED_SNAPSHOT')
                self.assertEqual(caught.exception.facts, {
                    'git_state_label': 'SNAPSHOT',
                    'snapshot_step': facts['snapshot_step'],
                    'inner_code': inner_code,
                })
                rendered = ' '.join((caught.exception.code,
                                     repr(caught.exception.facts),
                                     str(caught.exception)))
                self.assertNotIn('/private/path', rendered)
                self.assertNotIn('%(refname)', rendered)

    def test_git_read_failure_records_the_real_exit_status(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(task_completion.LLMToolError) as caught:
                task_completion._git_step(
                    temp, ('rev-parse', '--verify', 'HEAD'), limit=4096,
                    step='GIT_IDENTITY')
        error = caught.exception
        self.assertEqual(error.completion_code, 'GIT_INSPECTION_FAILED')
        self.assertEqual(error.snapshot_step, 'GIT_IDENTITY')
        self.assertEqual(error.git_subcommand, 'rev-parse')
        self.assertEqual(error.git_exit_code, 128)

    def test_baseline_git_identity_failure_keeps_d6_code_and_adds_facts(self):
        failure = snapshot_failure(
            'GIT_INSPECTION_FAILED', step='STATUS', subcommand='status',
            exit_code=1)
        with mock.patch('llmtool.developer_routes.base.task_completion.collect_git_snapshot',
                        side_effect=failure):
            with self.assertRaises(RouteError) as caught:
                run_route(self.route, request('.'), gate=lambda: True,
                          runner=lambda *args: self.fail('runner must not start'),
                          boundary=SnapshotBoundary(),
                          snapshot=lambda root: self.before)
        self.assertEqual(caught.exception.code, 'FAKE_D6_BINDING_INVALID')
        self.assertEqual(caught.exception.facts, {
            'snapshot_step': 'STATUS',
            'git_subcommand': 'status',
            'git_exit_code': 1,
            'inner_code': 'GIT_INSPECTION_FAILED',
        })

    def test_baseline_status_non_llmtool_failure_keeps_step_and_command(self):
        def git(root, args, *, limit=None, **kwargs):
            command = args[0]
            if command == 'status':
                raise OSError('synthetic status failure')
            if command == 'rev-parse':
                if '--show-toplevel' in args:
                    return str(root).encode()
                if '--git-common-dir' in args or '--git-dir' in args:
                    return (str(root) + '/missing-git-dir').encode()
                return b'a' * 40
            if command == 'branch':
                return b'main'
            raise AssertionError('unexpected Git read: ' + command)

        with tempfile.TemporaryDirectory() as temp:
            with mock.patch('llmtool.task_completion._git', side_effect=git):
                with self.assertRaises(RouteError) as caught:
                    run_route(self.route, request(temp), gate=lambda: True,
                              runner=lambda *args: self.fail('runner must not start'),
                              boundary=SnapshotBoundary(),
                              snapshot=lambda root: self.before)

        self.assertEqual(caught.exception.code, 'FAKE_D6_BINDING_INVALID')
        self.assertEqual(caught.exception.facts, {
            'snapshot_step': 'STATUS',
            'git_subcommand': 'status',
            'inner_code': 'EXCEPTION',
        })

    def test_invalid_utf8_git_output_records_step_and_command(self):
        for target in ('branch', 'rev-parse', 'rev-list'):
            with self.subTest(target=target):
                with tempfile.TemporaryDirectory() as temp:
                    def git(root, args, *, limit=None, step=None, **kwargs):
                        command = args[0]
                        if command == target:
                            return b'\xff'
                        if command == 'branch':
                            return b'main'
                        if command == 'rev-parse':
                            if '--git-dir' in args or '--git-common-dir' in args:
                                return b'/private/tmp/git-dir'
                            return b'a' * 40
                        if command in ('for-each-ref', 'ls-files', 'worktree'):
                            return b''
                        if command in ('config', 'symbolic-ref'):
                            raise task_completion.LLMToolError('synthetic missing')
                        raise AssertionError('unexpected Git read: ' + command)

                    with mock.patch('llmtool.developer_routes.base.task_completion._git',
                                    side_effect=git):
                        with self.assertRaises(RouteError) as caught:
                            capture_snapshot(temp)

                self.assertEqual(caught.exception.code, 'ROUTE_GIT_INSPECTION_FAILED')
                self.assertEqual(caught.exception.facts, {
                    'snapshot_step': 'GIT_IDENTITY',
                    'git_subcommand': target,
                    'inner_code': 'EXCEPTION',
                })
                rendered = ' '.join((caught.exception.code,
                                     repr(caught.exception.facts),
                                     str(caught.exception)))
                self.assertNotIn('/private/tmp', rendered)

    def test_porcelain_status_non_llmtool_failure_records_step_and_command(self):
        from llmtool.developer_routes import base as route_base
        with mock.patch.object(route_base.task_completion, '_git',
                               side_effect=OSError('synthetic status failure')):
            with self.assertRaises(RouteError) as caught:
                route_base._git_status_paths('/root')
        self.assertEqual(caught.exception.code, 'ROUTE_GIT_INSPECTION_FAILED')
        self.assertEqual(caught.exception.facts, {
            'snapshot_step': 'PORCELAIN_STATUS',
            'git_subcommand': 'status',
            'inner_code': 'EXCEPTION',
        })


if __name__ == '__main__':
    unittest.main()
