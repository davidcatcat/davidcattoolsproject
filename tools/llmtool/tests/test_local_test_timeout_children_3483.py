"""#3483: a module timeout ends every process the module started, in bounded time."""

import os
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from llmtool import task_completion
from llmtool import task_completion_part5 as part5
from llmtool.errors import LLMToolError

_CHILD_MODULE = '''\
import subprocess
import sys
import time

child = subprocess.Popen(
    [sys.executable, '-c', 'import time; time.sleep(300)'],
    start_new_session=True)
with open('child.pid', 'w', encoding='ascii') as handle:
    handle.write(str(child.pid))
time.sleep(300)
'''


def _gone(pid, wait=10.0):
    """True once the pid is absent or only a zombie awaiting its reaper."""
    end = time.monotonic() + wait
    while time.monotonic() < end:
        done = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              check=False)
        state = done.stdout.decode('ascii', 'replace').strip()
        if not state or state.startswith('Z'):
            return True
        time.sleep(.1)
    return False


class ModuleTimeoutEndsChildrenTests(unittest.TestCase):
    def setUp(self):
        self._root = tempfile.TemporaryDirectory()
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._root.cleanup)
        self.addCleanup(self._home.cleanup)
        self.root, self.home = self._root.name, self._home.name

    def _write(self, name, body):
        with open(os.path.join(self.root, name), 'w', encoding='utf-8') as handle:
            handle.write(body)

    def test_a_child_in_another_session_is_gone_and_the_runner_returns(self):
        self._write('leaver.py', _CHILD_MODULE)
        pid_file = os.path.join(self.root, 'child.pid')

        def _cleanup_child():
            try:
                with open(pid_file, encoding='ascii') as handle:
                    os.kill(int(handle.read()), 9)
            except (OSError, ValueError):
                pass
        self.addCleanup(_cleanup_child)

        started = time.monotonic()
        with patch.object(task_completion, '_TEST_TIMEOUT', 3), \
                patch.object(task_completion, '_TEST_TOTAL_TIMEOUT', 30):
            with self.assertRaises(LLMToolError) as caught:
                task_completion._run_registered_tests(
                    self.root, 'a' * 40, [('leaver.py', 'direct')], home=self.home)
        elapsed = time.monotonic() - started
        self.assertEqual(caught.exception.completion_code, 'TEST_RUNNER_TIMEOUT')
        # Module timeout plus the fixed kill bound, with slack.
        self.assertLess(elapsed, 3 + part5._KILL_WAIT_SECONDS + 5)
        self.assertTrue(os.path.exists(pid_file), 'the module did not start its child')
        with open(pid_file, encoding='ascii') as handle:
            child_pid = int(handle.read())
        self.assertTrue(_gone(child_pid), 'the other-session child is still running')

    def test_a_module_that_finishes_in_time_is_unchanged(self):
        self._write('quiet.py', 'print("ok")\n')
        with patch.object(task_completion, '_TEST_TIMEOUT', 10), \
                patch.object(task_completion, '_TEST_TOTAL_TIMEOUT', 30):
            evidence = task_completion._run_registered_tests(
                self.root, 'a' * 40, [('quiet.py', 'direct')], home=self.home)
        self.assertEqual([item['status'] for item in evidence], ['PASSED'])


class _StuckProcess:
    """A process that ignores the kill: its wait never finishes by itself."""
    pid = 2 ** 22 + 12345

    def __init__(self):
        self.wait_timeouts = []

    def poll(self):
        return None

    def kill(self):
        pass

    def wait(self, timeout=None):
        self.wait_timeouts.append(timeout)
        if timeout is None:
            raise AssertionError('unbounded wait')
        raise subprocess.TimeoutExpired('stuck', timeout)


class KillWaitIsBoundedTests(unittest.TestCase):
    def test_a_process_that_will_not_exit_does_not_hold_the_runner(self):
        process = _StuckProcess()
        started = time.monotonic()
        with patch.object(part5, '_KILL_WAIT_SECONDS', 0.3), \
                patch.object(part5, '_descendant_pids', return_value=[]), \
                patch.object(part5.os, 'killpg'), \
                patch.object(part5.os, 'kill'):
            part5._end_test_process(process)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(len(process.wait_timeouts), 1)
        self.assertLessEqual(process.wait_timeouts[0], 0.3)


if __name__ == '__main__':
    unittest.main()
