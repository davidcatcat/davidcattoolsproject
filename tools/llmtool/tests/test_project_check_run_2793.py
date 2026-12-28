"""Tests for project_check_step and selfdev_local_check.run_exported_local_check (#2793)."""

import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest import mock

from llmtool import local_check_runner
from llmtool import project_check_step
from llmtool import selfdev_local_check as slc

_COMMIT = 'a' * 40
# These tests are about the copy and its environment, not about containment.
PLAIN_RUN = local_check_runner.run_local_check
_PARENT_ONLY_NAMES = (
    'GIT_DIR',
    'GIT_CONFIG_GLOBAL',
    'GIT_CONFIG_SYSTEM',
    'GIT_ASKPASS',
    'SSH_AUTH_SOCK',
    'XDG_CONFIG_HOME',
    'PYTHONPATH',
    'LANG',
    'TZ',
)
_PARENT_MARKER = 'parent-only-value'


def _outcome(status=local_check_runner.STATUS_EXITED, exit_code=0):
    digest = local_check_runner.StreamDigest(
        sha256='0' * 64, bytes_seen=0, bytes_read=0, bytes_truncated=0)
    return local_check_runner.LocalCheckResult(
        status=status, exit_code=exit_code, duration_seconds=0.0,
        stdout=digest, stderr=digest)


class ProjectCheckRunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='llmtool-proj-check-test-')
        self.addCleanup(self._tmp.cleanup)
        self.temp_parent = Path(os.path.realpath(self._tmp.name))

    def _assert_nothing_left(self):
        self.assertEqual(os.listdir(self.temp_parent), [])

    def test_runs_in_fresh_copy_with_fixed_env_and_cleans_up(self):
        seen_dirs = []

        def export(tree_dir):
            seen_dirs.append(tree_dir)
            (Path(tree_dir) / 'marker.txt').write_text('exported\n', encoding='utf-8')

        parent_env = {name: _PARENT_MARKER for name in _PARENT_ONLY_NAMES}
        recorded_envs = []

        def recording_runner(_argv, _cwd, _timeout, _bound, env):
            recorded_envs.append(dict(env))
            return _outcome()

        with mock.patch.dict(os.environ, parent_env):
            parent_only = sorted(_PARENT_ONLY_NAMES)
            parent_home = os.environ.get('HOME')
            parent_tmpdir = os.environ.get('TMPDIR')
            script = (
                'import os, pathlib; '
                'names = set(os.environ); '
                'assert {"PATH", "HOME", "TMPDIR"} <= names, names; '
                f'assert names.isdisjoint({parent_only!r}), names; '
                f'assert {_PARENT_MARKER!r} not in os.environ.values(), os.environ; '
                f'assert os.environ["HOME"] != {parent_home!r}; '
                f'assert os.environ["TMPDIR"] != {parent_tmpdir!r}; '
                'assert pathlib.Path("marker.txt").read_text(encoding="utf-8") == "exported\\n"; '
                'base = os.path.dirname(os.getcwd()); '
                'assert os.path.isdir(os.environ["HOME"]); '
                'assert os.path.isdir(os.environ["TMPDIR"]); '
                'assert os.path.dirname(os.environ["HOME"]) == base; '
                'assert os.path.dirname(os.environ["TMPDIR"]) == base'
            )
            recorded = project_check_step.run_project_local_check(
                _COMMIT, [sys.executable, '-c', 'pass'], export,
                runner=recording_runner, temp_parent=str(self.temp_parent))
            first = project_check_step.run_project_local_check(
                _COMMIT, [sys.executable, '-c', script], export,
                runner=PLAIN_RUN, temp_parent=str(self.temp_parent))
            second = project_check_step.run_project_local_check(
                _COMMIT, [sys.executable, '-c', script], export,
                runner=PLAIN_RUN, temp_parent=str(self.temp_parent))

        self.assertTrue(recorded.passed)
        self.assertEqual(len(recorded_envs), 1)
        self.assertEqual(set(recorded_envs[0]), {'PATH', 'HOME', 'TMPDIR'})
        self.assertEqual(len(seen_dirs), 3)
        self.assertEqual(len(set(seen_dirs)), 3)
        for result in (first, second):
            self.assertIs(type(result), slc.SelfdevLocalCheckResult)
            self.assertEqual(result.backend, slc.BACKEND_LOCAL)
            self.assertEqual(result.commit, _COMMIT)
            self.assertEqual(result.outcome.status, local_check_runner.STATUS_EXITED)
            self.assertEqual(result.outcome.exit_code, 0)
            self.assertTrue(result.passed)
        self._assert_nothing_left()

    def test_cleanup_runs_when_check_fails_or_leaves_read_only_files(self):
        def export(tree_dir):
            (Path(tree_dir) / 'data.txt').write_text('x\n', encoding='utf-8')

        fail_script = (
            'import os; os.mkdir("locked"); open("locked/f", "w").close(); '
            'os.chmod("locked", 0o500); raise SystemExit(4)'
        )
        failed = project_check_step.run_project_local_check(
            _COMMIT, [sys.executable, '-c', fail_script], export,
            runner=PLAIN_RUN, temp_parent=str(self.temp_parent))
        self.assertFalse(failed.passed)
        self.assertEqual(failed.outcome.status, local_check_runner.STATUS_EXITED)
        self.assertEqual(failed.outcome.exit_code, 4)
        self._assert_nothing_left()

        def bad_runner(_argv, _cwd, _timeout, _bound, _env):
            raise RuntimeError('runner crashed')

        with self.assertRaises(slc.SelfdevLocalCheckError) as raised:
            project_check_step.run_project_local_check(
                _COMMIT, [sys.executable, '-c', 'pass'], export,
                runner=bad_runner, temp_parent=str(self.temp_parent))
        self.assertEqual(raised.exception.code, slc.SELFDEV_LOCAL_RUNNER_FAILED)
        self._assert_nothing_left()

        def bad_export(_tree_dir):
            raise slc.SelfdevLocalCheckError(slc.SELFDEV_LOCAL_EXPORT_FAILED)

        with self.assertRaises(slc.SelfdevLocalCheckError) as raised:
            project_check_step.run_project_local_check(
                _COMMIT, [sys.executable, '-c', 'pass'], bad_export,
                runner=PLAIN_RUN, temp_parent=str(self.temp_parent))
        self.assertEqual(raised.exception.code, slc.SELFDEV_LOCAL_EXPORT_FAILED)
        self._assert_nothing_left()

    def test_network_is_reachable_from_check(self):
        received = []
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(server.close)
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        port = server.getsockname()[1]

        def serve():
            conn, _addr = server.accept()
            with conn:
                data = conn.recv(16)
                received.append(data)
                conn.sendall(b'pong')

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()

        script = (
            'import socket; '
            f's = socket.create_connection(("127.0.0.1", {port}), timeout=5); '
            's.sendall(b"ping"); '
            'reply = s.recv(16); '
            's.close(); '
            'assert reply == b"pong", reply'
        )
        result = project_check_step.run_project_local_check(
            _COMMIT, [sys.executable, '-c', script], lambda _tree_dir: None,
            runner=PLAIN_RUN, temp_parent=str(self.temp_parent))
        thread.join(timeout=5)
        self.assertTrue(result.passed)
        self.assertEqual(received, [b'ping'])
        self._assert_nothing_left()

    def test_invalid_inputs_refuse_without_calling_export(self):
        called = []

        def export(tree_dir):
            called.append(tree_dir)

        for kwargs in (
            {'commit': 'HEAD'},
            {'argv': []},
            {'export': 'not-callable'},
            {'timeout_seconds': 0},
            {'max_output_bytes': -1},
            {'runner': None},  # It would be a run without containment.
        ):
            params = {
                'commit': _COMMIT,
                'argv': [sys.executable, '-c', 'pass'],
                'export': export,
                'runner': PLAIN_RUN,
                'temp_parent': str(self.temp_parent),
            }
            params.update(kwargs)
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(slc.SelfdevLocalCheckError) as raised:
                    project_check_step.run_project_local_check(**params)
                self.assertEqual(raised.exception.code, slc.SELFDEV_LOCAL_INPUT_INVALID)
        with self.assertRaises(TypeError):
            project_check_step.run_project_local_check(
                _COMMIT, [sys.executable, '-c', 'pass'], export)
        self.assertEqual(called, [])
        self._assert_nothing_left()

    def test_second_concurrent_run_refuses_busy(self):
        inner = {}

        def busy_runner(_argv, _cwd, _timeout, _bound, _env):
            try:
                project_check_step.run_project_local_check(
                    _COMMIT, [sys.executable, '-c', 'pass'],
                    lambda _tree_dir: None, runner=PLAIN_RUN,
                    temp_parent=str(self.temp_parent))
            except slc.SelfdevLocalCheckError as refusal:
                inner['code'] = refusal.code
            return _outcome()

        result = project_check_step.run_project_local_check(
            _COMMIT, [sys.executable, '-c', 'pass'], lambda _tree_dir: None,
            runner=busy_runner, temp_parent=str(self.temp_parent))
        self.assertTrue(result.passed)
        self.assertEqual(inner, {'code': slc.SELFDEV_LOCAL_BUSY})
        self._assert_nothing_left()


if __name__ == '__main__':
    unittest.main()
