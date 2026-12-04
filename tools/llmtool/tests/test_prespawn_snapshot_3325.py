"""#3325: pre-spawn snapshot/status refusals get their own retryable code."""

from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import start_failure
from llmtool.developer_routes import ClaudeRoute, RouteError, base as route_base

import test_start_failure as start_failure_fixture

SOURCE = start_failure_fixture.SOURCE
ROUTE_CODE_PATTERN = re.compile(r'[A-Z0-9_]{1,64}')


class _Boundary:
    def prepare(self, root, paths, state_dirs=()):
        return (), 'e' * 64

    def verify(self, root, paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': 'e' * 64}


class _NamedRoute(route_base.DeveloperRoute):
    """Minimal DeveloperRoute for testing route-prefixed pre-spawn codes."""

    def __init__(self, route_name):
        super().__init__({'executable': '/usr/bin/true'})
        self._route_name = route_name

    @property
    def name(self):
        return self._route_name

    @property
    def worker_key(self):
        return f'{self._route_name}-developer'

    @property
    def family(self):
        return self._route_name

    def validate_profile(self, model, effort):
        return model, effort

    def build_argv(self, executable, request):
        return [executable]

    def build_env(self, tmpdir):
        return {}

    def parse_output(self, stdout, stderr, log_text):
        return {'status': 'DONE', 'summary': 'ok'}

    def verified_model(self, log_text, requested):
        return requested

    def quota_exhausted(self, parsed, stderr):
        return False


class PreSpawnSnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def _request(self):
        return {
            'root': str(self.root),
            'model': 'claude-test-1',
            'effort': 'low',
            'expected_branch': 'task-branch',
            'expected_head': SOURCE,
            'write_paths': ['src.py'],
            'executable': '/usr/bin/true',
            'prompt': 'Plain task text.',
        }

    def _run_expecting_error(self, route, *, snapshot, status_paths, runner):
        git = SimpleNamespace(branch='task-branch', head=SOURCE, clean=True)
        with patch.object(route_base, 'resolve_route_timeout', return_value=60), \
                patch.object(route_base.task_completion, 'collect_git_snapshot',
                             return_value=git), \
                patch.object(route_base, '_git_status_paths',
                             side_effect=status_paths):
            with self.assertRaises(RouteError) as caught:
                route_base.run_route(
                    route,
                    self._request(),
                    gate=lambda: True,
                    runner=runner,
                    boundary=_Boundary(),
                    snapshot=snapshot,
                )
        return caught.exception

    def test_claude_prespawn_snapshot_and_status_failures_are_admitted(self):
        claude = ClaudeRoute({'executable': '/usr/bin/true'})

        def fail_runner(*args, **kwargs):
            raise AssertionError('the provider process must not start')

        def boom(_root):
            raise OSError('snapshot read failed')

        cases = (
            ('snapshot read', boom, lambda _root: ()),
            ('git status read', lambda _root: {'files': {}}, boom),
        )
        for name, snapshot_fn, status_fn in cases:
            with self.subTest(site=name):
                exc = self._run_expecting_error(
                    claude,
                    snapshot=snapshot_fn,
                    status_paths=status_fn,
                    runner=fail_runner,
                )
                self.assertEqual(exc.code, 'CLAUDE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT')
                self.assertIsNotNone(ROUTE_CODE_PATTERN.fullmatch(exc.code))
                self.assertEqual(exc.facts.get('git_state_label'), 'PRE_SPAWN_SNAPSHOT')
                self.assertIsNone(exc.execution_facts)

        record = start_failure_fixture.start_failure_record(
            error_code='CLAUDE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT')
        probe = start_failure_fixture.Probe()
        self.assertEqual(start_failure.record_checks(record), start_failure.Verdict(True, None))
        self.assertEqual(start_failure.retry_checks(record), start_failure.Verdict(True, None))
        self.assertEqual(start_failure.classify(record, probe), start_failure.Verdict(True, None))
        self.assertEqual(probe.calls, [(SOURCE, ['src.py'])])

    def test_claude_post_run_snapshot_and_status_failures_keep_old_code_and_are_refused(self):
        claude = ClaudeRoute({'executable': '/usr/bin/true'})

        def ok_runner(*args, **kwargs):
            return 0, b'', b''

        def fail_on_second_call():
            calls = {'count': 0}

            def fn(_root):
                calls['count'] += 1
                if calls['count'] == 1:
                    return {'files': {}}
                raise OSError('post-run read failed')

            return fn

        def status_fail_on_second_call():
            calls = {'count': 0}

            def fn(_root):
                calls['count'] += 1
                if calls['count'] == 1:
                    return ()
                raise OSError('post-run status failed')

            return fn

        cases = (
            ('post-run snapshot', fail_on_second_call(), lambda _root: ()),
            ('post-run status', lambda _root: {'files': {}}, status_fail_on_second_call()),
        )
        for name, snapshot_fn, status_fn in cases:
            with self.subTest(site=name):
                exc = self._run_expecting_error(
                    claude,
                    snapshot=snapshot_fn,
                    status_paths=status_fn,
                    runner=ok_runner,
                )
                self.assertEqual(exc.code, 'CLAUDE_GIT_STATE_CHANGED_SNAPSHOT')
                self.assertEqual(exc.facts.get('git_state_label'), 'SNAPSHOT')
                self.assertIsNotNone(exc.execution_facts)

        record = start_failure_fixture.start_failure_record(
            error_code='CLAUDE_GIT_STATE_CHANGED_SNAPSHOT')
        self.assertEqual(start_failure.record_checks(record), start_failure.Verdict(False, 2))
        self.assertEqual(start_failure.retry_checks(record), start_failure.Verdict(False, 2))
        self.assertEqual(
            start_failure.classify(record, start_failure_fixture.Probe()),
            start_failure.Verdict(False, 2),
        )

    def test_agy_and_opencode_routes_get_prefixed_codes_and_are_admitted(self):
        def fail_runner(*args, **kwargs):
            raise AssertionError('the provider process must not start')

        def boom(_root):
            raise OSError('snapshot read failed')

        for route_name, expected_code in (
            ('agy', 'AGY_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT'),
            ('opencode', 'OPENCODE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT'),
        ):
            with self.subTest(route=route_name):
                exc = self._run_expecting_error(
                    _NamedRoute(route_name),
                    snapshot=boom,
                    status_paths=lambda _root: (),
                    runner=fail_runner,
                )
                self.assertEqual(exc.code, expected_code)
                self.assertIsNotNone(ROUTE_CODE_PATTERN.fullmatch(exc.code))
                self.assertNotIn(exc.code, start_failure.START_FAILURE_CODES)
                self.assertIn(exc.code, start_failure.ROUTE_START_FAILURE_CODES[route_name])

                claude_record = start_failure_fixture.start_failure_record(error_code=exc.code)
                self.assertEqual(
                    start_failure.record_checks(claude_record),
                    start_failure.Verdict(False, 2),
                )
                self.assertEqual(
                    start_failure.retry_checks(claude_record),
                    start_failure.Verdict(False, 2),
                )

                own_record = start_failure_fixture.start_failure_record(
                    provider_profile=route_name,
                    error_code=exc.code,
                )
                probe = start_failure_fixture.Probe()
                self.assertEqual(
                    start_failure.record_checks(own_record),
                    start_failure.Verdict(True, None),
                )
                self.assertEqual(
                    start_failure.retry_checks(own_record),
                    start_failure.Verdict(True, None),
                )
                self.assertEqual(
                    start_failure.classify(own_record, probe),
                    start_failure.Verdict(True, None),
                )
                self.assertEqual(probe.calls, [(SOURCE, ['src.py'])])


if __name__ == '__main__':
    unittest.main()
