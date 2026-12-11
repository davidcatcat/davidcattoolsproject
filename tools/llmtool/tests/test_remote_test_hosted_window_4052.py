"""#4052: a hosted run, started with no limits, gets the time its modules need.

The clock is a value the test sets; nothing is timed.
"""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import remote_test, repair_policy

_SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'remote_test_receipt.py'
_SPEC = importlib.util.spec_from_file_location('remote_test_receipt_4052', _SCRIPT)
receipt_script = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(receipt_script)

_SHA = 'a' * 40


def _git(cmd):
    if 'status' in cmd:
        return 0, b'', b''
    return 0, (_SHA if cmd[-1] == 'HEAD' else 'c' * 40).encode(), b''


class HostedWindowTests(unittest.TestCase):
    def _run(self, count, clock_after_first):
        """Return the exit code and the limit of each module that ran.

        The first module leaves the clock at ``clock_after_first``, so the
        second module's limit is what the whole run has left.
        """
        now = [0]
        limits = []

        def runner(python, src, module, timeout):
            limits.append(timeout)
            now[0] = clock_after_first if len(limits) == 1 else now[0] + timeout
            return 0, b'Ran 1 test in 0.001s\n\nOK\n', b'', False

        with tempfile.TemporaryDirectory() as directory, \
                contextlib.redirect_stdout(io.StringIO()):
            code = receipt_script.main(
                ['run', '--src', directory, '--python', sys.executable,
                 '--out', str(Path(directory) / 'out'), '--sha', _SHA,
                 '--fetch-head', _SHA,
                 *(f'test_m{index:04d}' for index in range(count))],
                runner=runner, clock=lambda: now[0], git=_git)
        return code, limits

    @contextlib.contextmanager
    def _policy(self, **values):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'policy.json'
            path.write_text(json.dumps(values), encoding='utf-8')
            with mock.patch.object(receipt_script, '_POLICY_PATH', path):
                yield

    def test_the_whole_run_limit_follows_the_number_of_modules(self):
        for count, total in ((2, 540), (5, 960), (920, 920 * 180 + 60)):
            with self.subTest(count=count):
                self.assertEqual(self._run(count, total - 7)[1], [180, 7])

    def test_the_rule_is_the_one_of_the_ec2_run(self):
        # A window longer than any of these runs: the hosted run has no SSH call.
        for count in (1, 2, 3, 9, 25, 920):
            with self.subTest(count=count):
                self.assertEqual(
                    receipt_script._run_limits(count),
                    remote_test._remote_test_timeouts(10 ** 7, module_count=count))
        self.assertEqual(
            (receipt_script._MODULE_TIMEOUT, receipt_script._TOTAL_TIMEOUT,
             receipt_script._WORK_RESERVE_SECONDS),
            (repair_policy.REMOTE_TEST_MODULE_TIMEOUT_SECONDS,
             repair_policy.REMOTE_TEST_TOTAL_TIMEOUT_SECONDS,
             remote_test._REMOTE_WORK_RESERVE_SECONDS))

    def test_a_changed_policy_value_changes_the_limits(self):
        with self._policy(remote_test_module_timeout_seconds=200,
                          remote_test_total_timeout_seconds=700):
            self.assertEqual(self._run(2, 700 - 7)[1], [200, 7])
            self.assertEqual(self._run(20, 20 * 200 + 60 - 7)[1], [200, 7])
        with self._policy(remote_test_work_reserve_seconds=90):
            self.assertEqual(self._run(20, 20 * 180 + 90 - 7)[1], [180, 7])

    def test_a_policy_that_cannot_be_honoured_runs_no_module(self):
        for value in (481, 0, True, '180'):
            with self.subTest(value=value), self._policy(
                    remote_test_module_timeout_seconds=value):
                self.assertEqual(self._run(2, 0), (40, []))


if __name__ == '__main__':
    unittest.main()
