"""Tests for llmtool.local_check_runner (A13.2 local check execution)."""

import dataclasses
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from llmtool import local_check_runner as lcr


class LocalCheckRunnerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='llmtool-local-check-')
        self.addCleanup(self._tmp.cleanup)
        self.workdir = Path(self._tmp.name)

    def test_success_records_exit_code_hashes_counts_and_null_stdin(self):
        script = (
            "import sys; "
            "data = sys.stdin.read(); "
            "assert data == '', repr(data); "
            "sys.stdout.write('hello-out'); "
            "sys.stderr.write('hello-err')"
        )
        result = lcr.run_local_check(
            [sys.executable, '-c', script],
            cwd=str(self.workdir),
            timeout_seconds=10.0,
            max_output_bytes=1024,
            env={},
        )
        self.assertIs(type(result), lcr.LocalCheckResult)
        self.assertEqual(result.status, lcr.STATUS_EXITED)
        self.assertEqual(result.exit_code, 0)
        self.assertFalse(result.timed_out)
        self.assertEqual(result.execution_mode, lcr.LOCAL_EXECUTION_MODE)
        self.assertGreaterEqual(result.duration_seconds, 0.0)

        self.assertEqual(result.stdout.sha256, hashlib.sha256(b'hello-out').hexdigest())
        self.assertEqual(result.stdout.bytes_seen, 9)
        self.assertEqual(result.stdout.bytes_read, 9)
        self.assertEqual(result.stdout.bytes_truncated, 0)

        self.assertEqual(result.stderr.sha256, hashlib.sha256(b'hello-err').hexdigest())
        self.assertEqual(result.stderr.bytes_seen, 9)
        self.assertEqual(result.stderr.bytes_read, 9)
        self.assertEqual(result.stderr.bytes_truncated, 0)

    def test_non_zero_exit_is_recorded_without_retry(self):
        with mock.patch.object(
            lcr.subprocess, 'Popen', wraps=subprocess.Popen
        ) as popen_spy:
            result = lcr.run_local_check(
                [sys.executable, '-c', 'import sys; sys.exit(7)'],
                cwd=self.workdir,
                timeout_seconds=10,
                max_output_bytes=1024,
                env={},
            )
        self.assertEqual(popen_spy.call_count, 1)
        self.assertEqual(result.status, lcr.STATUS_EXITED)
        self.assertEqual(result.exit_code, 7)
        self.assertFalse(result.timed_out)

    def test_timeout_kills_whole_process_group_without_retry(self):
        pid_file = self.workdir / 'grandchild.pid'
        script = (
            "import pathlib, subprocess, sys, time; "
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid), encoding='utf-8'); "
            "time.sleep(60)"
        )
        with mock.patch.object(
            lcr.subprocess, 'Popen', wraps=subprocess.Popen
        ) as popen_spy:
            result = lcr.run_local_check(
                [sys.executable, '-c', script],
                cwd=str(self.workdir),
                timeout_seconds=0.5,
                max_output_bytes=1024,
                env={},
            )
        self.assertEqual(popen_spy.call_count, 1)
        self.assertEqual(result.status, lcr.STATUS_TIMEOUT)
        self.assertIsNone(result.exit_code)
        self.assertTrue(result.timed_out)
        self.assertGreaterEqual(result.duration_seconds, 0.4)

        self.assertTrue(pid_file.exists(), 'child did not record grandchild pid before timeout')
        grandchild_pid = int(pid_file.read_text(encoding='utf-8').strip())
        deadline = time.monotonic() + 2.0
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(grandchild_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        self.assertFalse(alive, 'grandchild process should be killed with process group')

    def test_inherited_pipe_grandchild_does_not_hang_or_race(self):
        pid_file = self.workdir / 'inherited.pid'
        script = (
            "import pathlib, subprocess, sys; "
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid), encoding='utf-8'); "
            "sys.stdout.write('parent-out'); "
            "sys.stdout.flush()"
        )
        with mock.patch.object(
            lcr, '_join_threads', wraps=lcr._join_threads
        ) as join_spy:
            result = lcr.run_local_check(
                [sys.executable, '-c', script],
                cwd=str(self.workdir),
                timeout_seconds=0.5,
                max_output_bytes=1024,
                env={},
            )
        self.assertEqual(result.status, lcr.STATUS_TIMEOUT)
        self.assertIsNone(result.exit_code)
        self.assertTrue(result.timed_out)
        self.assertGreaterEqual(result.duration_seconds, 0.4)
        self.assertGreaterEqual(join_spy.call_count, 1)
        self.assertLessEqual(join_spy.call_args_list[0].args[1], 0.5)
        self.assertEqual(result.stdout.sha256, hashlib.sha256(b'parent-out').hexdigest())
        self.assertEqual(result.stdout.bytes_seen, 10)
        self.assertEqual(result.stdout.bytes_read, 10)
        self.assertEqual(result.stdout.bytes_truncated, 0)

        self.assertTrue(pid_file.exists(), 'child did not record grandchild pid')
        grandchild_pid = int(pid_file.read_text(encoding='utf-8').strip())
        deadline = time.monotonic() + 2.0
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(grandchild_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        self.assertFalse(alive, 'inherited-pipe grandchild should be killed on timeout')

    def test_child_output_after_parent_exit_within_timeout_is_accounted(self):
        script = (
            "import subprocess, sys; "
            "subprocess.Popen([sys.executable, '-c', "
            "'import sys, time; time.sleep(0.1); sys.stdout.write(\"child-out\"); sys.stdout.flush()']); "
            "sys.stdout.write('parent-out'); "
            "sys.stdout.flush()"
        )
        result = lcr.run_local_check(
            [sys.executable, '-c', script],
            cwd=str(self.workdir),
            timeout_seconds=5.0,
            max_output_bytes=1024,
            env={},
        )
        self.assertEqual(result.status, lcr.STATUS_EXITED)
        self.assertEqual(result.exit_code, 0)
        self.assertFalse(result.timed_out)
        self.assertEqual(result.stdout.sha256, hashlib.sha256(b'parent-outchild-out').hexdigest())
        self.assertEqual(result.stdout.bytes_seen, 19)
        self.assertEqual(result.stdout.bytes_read, 19)
        self.assertEqual(result.stdout.bytes_truncated, 0)

    def test_output_bound_counts_seen_read_and_truncated(self):
        script = (
            "import sys; "
            "sys.stdout.buffer.write(b'A' * 20000); "
            "sys.stderr.buffer.write(b'B' * 50)"
        )
        result = lcr.run_local_check(
            [sys.executable, '-c', script],
            cwd=str(self.workdir),
            timeout_seconds=10.0,
            max_output_bytes=10000,
            env={},
        )
        self.assertEqual(result.status, lcr.STATUS_EXITED)
        self.assertEqual(result.exit_code, 0)

        self.assertEqual(result.stdout.bytes_seen, 20000)
        self.assertEqual(result.stdout.bytes_read, 10000)
        self.assertEqual(result.stdout.bytes_truncated, 10000)
        self.assertEqual(result.stdout.sha256, hashlib.sha256(b'A' * 10000).hexdigest())

        self.assertEqual(result.stderr.bytes_seen, 50)
        self.assertEqual(result.stderr.bytes_read, 50)
        self.assertEqual(result.stderr.bytes_truncated, 0)
        self.assertEqual(result.stderr.sha256, hashlib.sha256(b'B' * 50).hexdigest())

    def test_zero_output_bound_hashes_empty_bytes_and_counts_truncated(self):
        result = lcr.run_local_check(
            [sys.executable, '-c', "import sys; sys.stdout.write('twenty-bytes-output!')"],
            cwd=str(self.workdir),
            timeout_seconds=10.0,
            max_output_bytes=0,
            env={},
        )
        self.assertEqual(result.stdout.bytes_seen, 20)
        self.assertEqual(result.stdout.bytes_read, 0)
        self.assertEqual(result.stdout.bytes_truncated, 20)
        self.assertEqual(result.stdout.sha256, hashlib.sha256(b'').hexdigest())

    def test_environment_isolation_omits_parent_only_variables(self):
        out_file = self.workdir / 'env.json'
        script = (
            "import json, os, pathlib; "
            f"pathlib.Path({str(out_file)!r}).write_text("
            "json.dumps({'parent': os.environ.get('PARENT_ONLY_VAR'), "
            "'allowed': os.environ.get('ALLOWED_VAR')}), encoding='utf-8')"
        )
        with mock.patch.dict(os.environ, {'PARENT_ONLY_VAR': 'parent-only-value'}):
            result = lcr.run_local_check(
                [sys.executable, '-c', script],
                cwd=str(self.workdir),
                timeout_seconds=10.0,
                max_output_bytes=1024,
                env={'ALLOWED_VAR': 'allowed-value'},
            )
        self.assertEqual(result.exit_code, 0)
        recorded = json.loads(out_file.read_text(encoding='utf-8'))
        self.assertIsNone(recorded['parent'])
        self.assertEqual(recorded['allowed'], 'allowed-value')

    def test_no_shell_interpretation_of_metacharacters(self):
        marker_file = self.workdir / 'argv.txt'
        payload = "; echo INJECTED | cat && $(exit 9) `uname` > should_not_exist"
        script = (
            "import pathlib, sys; "
            f"pathlib.Path({str(marker_file)!r}).write_text(sys.argv[1], encoding='utf-8')"
        )
        result = lcr.run_local_check(
            [sys.executable, '-c', script, payload],
            cwd=str(self.workdir),
            timeout_seconds=10.0,
            max_output_bytes=1024,
            env={},
        )
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(marker_file.read_text(encoding='utf-8'), payload)
        self.assertFalse((self.workdir / 'should_not_exist').exists())

    def test_no_output_text_appears_in_result(self):
        marker = 'UNIQUE_OUTPUT_MARKER_TEXT'
        script = f"import sys; sys.stdout.write({marker!r}); sys.stderr.write({marker!r})"
        result = lcr.run_local_check(
            [sys.executable, '-c', script],
            cwd=str(self.workdir),
            timeout_seconds=10.0,
            max_output_bytes=1024,
            env={},
        )
        self.assertEqual(result.exit_code, 0)
        serialized = json.dumps(dataclasses.asdict(result))
        self.assertNotIn(marker, serialized)
        self.assertNotIn(marker, repr(result))

    def _assert_refusal(self, expected_code, sentinel, **overrides):
        params = dict(
            argv=[sys.executable, '-c', 'pass'],
            cwd=str(self.workdir),
            timeout_seconds=10.0,
            max_output_bytes=1024,
            env={},
        )
        params.update(overrides)
        with self.assertRaises(lcr.LocalCheckError) as caught:
            lcr.run_local_check(**params)
        exc = caught.exception
        self.assertEqual(exc.code, expected_code)
        self.assertEqual(str(exc), expected_code)
        self.assertEqual(exc.args, (expected_code,))
        if sentinel:
            self.assertNotIn(sentinel, str(exc))
            self.assertNotIn(sentinel, repr(exc))

    def test_refuses_bad_argv_without_values(self):
        for bad_argv in (
            None,
            'sentinel-argv-string',
            [],
            [''],
            [123],
            ['sentinel-with-\x00-nul'],
            {'sentinel-set'},
        ):
            with self.subTest(bad_argv=bad_argv):
                self._assert_refusal(
                    lcr.LOCAL_CHECK_ARGV_INVALID, 'sentinel', argv=bad_argv
                )

    def test_refuses_bad_cwd_without_values(self):
        file_path = self.workdir / 'sentinel-file'
        file_path.write_text('x', encoding='utf-8')
        missing_dir = self.workdir / 'sentinel-missing'
        for bad_cwd in (
            None,
            123,
            '',
            'relative/sentinel-dir',
            str(missing_dir),
            str(file_path),
            str(self.workdir) + '/\x00sentinel',
        ):
            with self.subTest(bad_cwd=bad_cwd):
                self._assert_refusal(
                    lcr.LOCAL_CHECK_CWD_INVALID, 'sentinel', cwd=bad_cwd
                )

    def test_refuses_bad_timeout_without_values(self):
        for bad_timeout in (
            None,
            True,
            False,
            0,
            0.0,
            -0.0,
            -5,
            float('nan'),
            float('inf'),
            float('-inf'),
            lcr.MAX_TIMEOUT_SECONDS + 1,
            10 ** 400,
            -(10 ** 400),
            'sentinel-timeout',
        ):
            with self.subTest(bad_timeout=bad_timeout):
                self._assert_refusal(
                    lcr.LOCAL_CHECK_TIMEOUT_INVALID, 'sentinel', timeout_seconds=bad_timeout
                )

    def test_refuses_bad_output_bound_without_values(self):
        for bad_bound in (
            None,
            True,
            -1,
            1.5,
            lcr.MAX_OUTPUT_BYTES + 1,
            'sentinel-bound',
        ):
            with self.subTest(bad_bound=bad_bound):
                self._assert_refusal(
                    lcr.LOCAL_CHECK_OUTPUT_BOUND_INVALID, 'sentinel', max_output_bytes=bad_bound
                )

    def test_refuses_bad_env_without_values(self):
        for bad_env in (
            None,
            ['SENTINEL=1'],
            {1: 'sentinel'},
            {'': 'sentinel'},
            {'BAD=SENTINEL': 'val'},
            {'BAD\x00SENTINEL': 'val'},
            {'KEY': 1},
            {'KEY': 'val\x00sentinel'},
        ):
            with self.subTest(bad_env=bad_env):
                self._assert_refusal(
                    lcr.LOCAL_CHECK_ENV_INVALID, 'sentinel', env=bad_env
                )

    def test_refuses_missing_executable_without_values_or_retry(self):
        missing_exe = str(self.workdir / 'sentinel-missing-binary')
        with mock.patch.object(
            lcr.subprocess, 'Popen', wraps=subprocess.Popen
        ) as popen_spy:
            self._assert_refusal(
                lcr.LOCAL_CHECK_SPAWN_FAILED,
                'sentinel-missing-binary',
                argv=[missing_exe],
            )
        self.assertEqual(popen_spy.call_count, 1)


if __name__ == '__main__':
    unittest.main()
