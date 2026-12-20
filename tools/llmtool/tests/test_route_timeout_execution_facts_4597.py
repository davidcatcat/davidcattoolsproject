"""#4597 piece 1: TIMEOUT RouteError from run_route carries execution facts."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from llmtool.developer_routes.base import RouteError, capture_snapshot, run_route

try:
    from test_developer_route_contract import FakeBoundary, FakeRoute
except ImportError:
    from tests.test_developer_route_contract import FakeBoundary, FakeRoute


def _real_git_request(root):
    git = shutil.which('git') or '/usr/bin/git'
    subprocess.run([git, 'init', str(root)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run([git, '-C', str(root), 'config', 'user.name', 'Test'], check=True)
    subprocess.run([git, '-C', str(root), 'config', 'user.email', 'test@example.invalid'], check=True)
    (root / 'out.txt').write_text('before\n')
    subprocess.run([git, '-C', str(root), 'add', 'out.txt'], check=True)
    subprocess.run([git, '-C', str(root), 'commit', '-m', 'initial'], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    branch = subprocess.check_output([git, '-C', str(root), 'branch', '--show-current'],
                                     text=True).strip()
    head = subprocess.check_output([git, '-C', str(root), 'rev-parse', 'HEAD'],
                                   text=True).strip()
    return {
        'root': str(root),
        'model': 'fake-model',
        'effort': 'low',
        'expected_branch': branch,
        'expected_head': head,
        'write_paths': ['out.txt'],
        'executable': '/fake/cli',
        'log_path': '/nonexistent/fake-log',
    }


class RouteTimeoutExecutionFactsTests(unittest.TestCase):

    def _run_timeout(self, error_factory, cleanup_status=None):
        route = FakeRoute({})
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'repo'
            root.mkdir()
            request = _real_git_request(root)

            def runner(*_args):
                raise error_factory()

            if cleanup_status is not None:
                runner.last_cleanup_status = cleanup_status

            with self.assertRaises(RouteError) as caught:
                run_route(route, request, gate=lambda: True, runner=runner,
                          boundary=FakeBoundary(), snapshot=capture_snapshot)
            return caught.exception

    def test_timeout_carries_execution_facts_and_cleanup_status(self):
        error_cases = (
            ('TimeoutError', lambda: TimeoutError()),
            ('TimeoutExpired', lambda: subprocess.TimeoutExpired(cmd=['/fake/cli'], timeout=1)),
        )
        cleanup_cases = (
            ('confirmed', 'CONFIRMED', 'CONFIRMED'),
            ('missing', None, 'UNKNOWN'),
            ('unknown', 'UNKNOWN', 'UNKNOWN'),
        )
        for error_name, error_factory in error_cases:
            for label, given_status, expected_status in cleanup_cases:
                with self.subTest(error=error_name, cleanup=label):
                    exc = self._run_timeout(error_factory, cleanup_status=given_status)
                    self.assertEqual(exc.code, 'FAKE_TIMEOUT')
                    self.assertIsNone(exc.provider_evidence)
                    facts = exc.execution_facts
                    self.assertIsInstance(facts, dict)
                    self.assertEqual(
                        set(facts),
                        {'process_exit_code', 'stdout_sha256', 'elapsed_ms', 'cleanup_status'},
                    )
                    self.assertIsNone(facts['process_exit_code'])
                    self.assertIsNone(facts['stdout_sha256'])
                    self.assertIs(type(facts['elapsed_ms']), int)
                    self.assertGreaterEqual(facts['elapsed_ms'], 0)
                    self.assertEqual(facts['cleanup_status'], expected_status)


if __name__ == '__main__':
    unittest.main()
