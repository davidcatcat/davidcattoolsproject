"""#4705: the gw-agent availability probe holds the fast-forward writer lock.

The probe call is real; its route call and Git snapshot are replaced in-process
so no gateway or network is used. All values are synthetic.
"""

import copy
import fcntl
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from llmtool import task_completion, task_submission_cli  # noqa: E402
from llmtool.developer_routes import RouteError, load_route_config  # noqa: E402

import review_trust_fixture  # noqa: E402
import worker_policy_fixture  # noqa: E402

HEAD = 'a' * 40


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


class GwProbeFastForwardLockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        worker_policy_fixture.install(self)

        package = self.root / 'gateway-package'
        package.mkdir(mode=0o700)
        (package / 'api_agent_gateway').mkdir(mode=0o700)
        self.route_config = load_route_config()['routes']['gw-agent']
        self.route_config['package_path'] = str(package)

        self.expected_lock = False
        self.gateway_error = None
        self.snapshot_calls = []
        self.route_calls = []
        self.snapshot = SimpleNamespace(root=str(self.root), head=HEAD,
                                        branch='main')
        for patcher in (
                patch.object(task_submission_cli, 'load_route_config',
                             side_effect=lambda: {'routes': {
                                 'gw-agent': copy.deepcopy(self.route_config)}}),
                patch.object(task_submission_cli.gateway_profiles, 'load_gateway_profile',
                             return_value={'base_url': 'http://gateway.invalid',
                                           'model': 'gw', 'max_output_tokens': 16384}),
                patch.object(task_submission_cli, 'trust', SimpleNamespace(
                    load_trust=lambda: SimpleNamespace(
                        canonical_root=str(self.root)))),
                patch.object(task_completion, 'collect_git_snapshot',
                             side_effect=self._snapshot),
                patch.object(task_submission_cli, 'for_platform', return_value=object()),
                patch.object(task_submission_cli, 'cleanup_audit_copies'),
                patch.object(task_submission_cli, 'run_route', side_effect=self._route)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _lock_path(self):
        return self.root / '.git' / 'llmtool-ff-lock'

    def _lock_is_held(self):
        fd = os.open(self._lock_path(), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        finally:
            os.close(fd)

    def _assert_lock_free(self):
        self.assertFalse(self._lock_is_held())

    def _snapshot(self, root):
        self.snapshot_calls.append(root)
        if self.expected_lock:
            self.assertTrue(self._lock_is_held())
        return self.snapshot

    def _route(self, route, request, **_kwargs):
        self.route_calls.append((route, request))
        if self.expected_lock:
            self.assertTrue(self._lock_is_held())
        if self.gateway_error is not None:
            raise self.gateway_error
        return SimpleNamespace(status='DONE')

    def _probe(self):
        return task_submission_cli._gw_agent_probe_call()

    def _make_git_dir(self):
        (self.root / '.git').mkdir()

    def test_probe_holds_lock_during_snapshot_and_route_and_releases_on_return(self):
        self._make_git_dir()
        self.expected_lock = True
        result = self._probe()
        self.assertEqual(result, {'tcp': 'PASS', 'auth': 'PASS',
                                  'inference': 'PASS'})
        self.assertEqual(len(self.snapshot_calls), 1)
        self.assertEqual(len(self.route_calls), 1)
        self._assert_lock_free()

    def test_probe_releases_lock_when_route_raises(self):
        self._make_git_dir()
        self.expected_lock = True
        self.gateway_error = RouteError('GW_AGENT_TIMEOUT')
        with self.assertRaises(RouteError):
            self._probe()
        self.assertEqual(len(self.route_calls), 1)
        self._assert_lock_free()

    def test_probe_runs_without_lock_when_root_has_no_git_dir(self):
        result = self._probe()
        self.assertEqual(result, {'tcp': 'PASS', 'auth': 'PASS',
                                  'inference': 'PASS'})
        self.assertEqual(self.snapshot_calls, [str(self.root)])
        self.assertEqual(len(self.route_calls), 1)
        self.assertEqual(self.route_calls[0][1]['task']['read_paths'],
                         ['README.md'])
        self.assertFalse((self.root / '.git').exists())


if __name__ == '__main__':
    unittest.main()
