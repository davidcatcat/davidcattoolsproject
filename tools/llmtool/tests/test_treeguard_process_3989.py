"""#3989: llmtool starts TreeGuard once as a separate program.

The fake TreeGuard is written into a temporary folder by this test; the
module under test starts it with the Python interpreter the test itself
runs on, so the real start, the environment, the timeout and the output
size limit are exercised.  The lease token is an ordinary test value; no
credential-shaped string appears in these tests.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from llmtool import treeguard_process


def _make_treeguard(folder):
    """Write a fake ``treeguard`` package into ``folder``."""
    (Path(folder) / 'treeguard').mkdir(parents=True)
    (Path(folder) / 'treeguard' / '__init__.py').write_text('', encoding='utf-8')
    (Path(folder) / 'treeguard' / '__main__.py').write_text(
        "import os, sys\n"
        "print('treeguard: ' + ' '.join(sys.argv[1:]))\n"
        "print('lease:' + ('present' if 'TREEGUARD_LEASE' in os.environ "
        "else 'absent'), end='')\n"
        "if sys.argv[1:] == ['fail']:\n"
        "    sys.exit(3)\n",
        encoding='utf-8')
    return Path(folder) / 'treeguard'


class TreeGuardProcessTest(unittest.TestCase):
    def test_finished_run_gives_back_printed_text_and_exit_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            _make_treeguard(tmp)
            result = treeguard_process.run_treeguard(
                tmp, ['one', 'two'], time_limit=60)
        self.assertIsNotNone(result)
        self.assertEqual(result.exit_status, 0)
        self.assertEqual(result.output, 'treeguard: one two\nlease:absent')

    def test_non_zero_exit_status_is_returned_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            _make_treeguard(tmp)
            result = treeguard_process.run_treeguard(
                tmp, ['fail'], time_limit=60)
        self.assertIsNotNone(result)
        self.assertEqual(result.exit_status, 3)
        self.assertEqual(result.output, 'treeguard: fail\nlease:absent')

    def test_program_that_cannot_start_gives_no_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / 'not-there'
            result = treeguard_process.run_treeguard(
                missing, [], time_limit=60)
        self.assertIsNone(result)

    def test_running_past_the_time_limit_gives_no_result(self):
        # The limit is far below one second and the process stays started,
        # so subprocess.run raises TimeoutExpired and there is no result.
        with tempfile.TemporaryDirectory() as tmp:
            _make_treeguard(tmp)
            result = treeguard_process.run_treeguard(
                tmp, [], time_limit=0.0000001)
        self.assertIsNone(result)

    def test_printing_far_too_much_gives_no_result(self):
        saved = treeguard_process.MAX_OUTPUT_BYTES
        try:
            treeguard_process.MAX_OUTPUT_BYTES = 2
            with tempfile.TemporaryDirectory() as tmp:
                _make_treeguard(tmp)
                result = treeguard_process.run_treeguard(
                    tmp, [], time_limit=60)
            self.assertIsNone(result)
        finally:
            treeguard_process.MAX_OUTPUT_BYTES = saved

    def test_lease_token_reaches_treeguard_through_the_environment(self):
        seen = {}
        original = treeguard_process._run_once

        def fake_run_once(command, cwd, env, time_limit):
            seen['command'] = command
            seen['cwd'] = cwd
            seen['env'] = env
            seen['time_limit'] = time_limit
            return original(command, cwd, env, time_limit)

        treeguard_process._run_once = fake_run_once
        try:
            with tempfile.TemporaryDirectory() as tmp:
                _make_treeguard(tmp)
                result = treeguard_process.run_treeguard(
                    tmp, ['go'], time_limit=60,
                    lease_token='tg-lease-000')
        finally:
            treeguard_process._run_once = original
        # The token reached TreeGuard through the environment it ran with
        # (the captured env is the one the real subprocess call receives),
        # and the child saw the variable set.
        expected_env = dict(os.environ)
        expected_env['TREEGUARD_LEASE'] = 'tg-lease-000'
        self.assertEqual(seen['env'], expected_env)
        for value in seen['command']:
            self.assertNotIn('tg-lease-000', value,
                             'lease token must not be an argument')
        self.assertEqual(seen['cwd'], tmp)
        self.assertIsNotNone(result)
        self.assertIn('lease:present', result.output,
                      'the child saw the lease variable in its environment')
        self.assertNotIn('tg-lease-000', repr(result),
                         'lease token must not appear in the result')

    def test_treeguard_is_started_at_most_once(self):
        calls = {'count': 0}
        saved_limit = treeguard_process.MAX_OUTPUT_BYTES
        original = treeguard_process._run_once

        def counting(command, cwd, env, time_limit):
            calls['count'] += 1
            return original(command, cwd, env, time_limit)

        treeguard_process._run_once = counting
        try:
            with tempfile.TemporaryDirectory() as tmp:
                missing = Path(tmp) / 'not-there'
                self.assertIsNone(treeguard_process.run_treeguard(
                    missing, [], time_limit=60))
                _make_treeguard(tmp)
                self.assertIsNone(treeguard_process.run_treeguard(
                    tmp, [], time_limit=0.0000001))
                treeguard_process.MAX_OUTPUT_BYTES = 2
                try:
                    self.assertIsNone(treeguard_process.run_treeguard(
                        tmp, [], time_limit=60))
                finally:
                    treeguard_process.MAX_OUTPUT_BYTES = saved_limit
        finally:
            treeguard_process._run_once = original
        self.assertEqual(calls['count'], 3)


if __name__ == '__main__':
    unittest.main()
