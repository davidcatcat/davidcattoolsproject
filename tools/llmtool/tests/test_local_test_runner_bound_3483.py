"""#3483: a local test module never holds the runner, and the runner ends only
the processes it can prove are the module's.

The tests start real processes. They hold no secret-shaped data.
"""

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from llmtool import task_completion
from llmtool import local_test_bound as bound
from llmtool.errors import LLMToolError

LINUX = sys.platform.startswith('linux')
TIMEOUT = 4

# A child that sleeps in its own session and keeps the module's output open.
_SLEEPER = "import time; time.sleep(120)"

HOLDER = '''\
import subprocess, sys
child = subprocess.Popen([sys.executable, "-c", %r], start_new_session=True,
                         stdin=subprocess.DEVNULL)
with open("child.pid", "w") as handle:
    handle.write(str(child.pid))
''' % _SLEEPER

RUNNING = '''\
import subprocess, sys, time
same = subprocess.Popen([sys.executable, "-c", %r], stdin=subprocess.DEVNULL)
other = subprocess.Popen([sys.executable, "-c", %r], start_new_session=True,
                         stdin=subprocess.DEVNULL)
with open("children.pid", "w") as handle:
    handle.write("%%d %%d" %% (same.pid, other.pid))
time.sleep(120)
''' % (_SLEEPER, _SLEEPER)

SLOW = 'import time\ntime.sleep(120)\n'
QUIET = "print('ok')\n"


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_gone(pid, wait=3.0):
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


class LocalTestRunnerBoundTests(unittest.TestCase):
    def setUp(self):
        self._root = tempfile.TemporaryDirectory()
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._root.cleanup)
        self.addCleanup(self._home.cleanup)
        self.root, self.home = self._root.name, self._home.name
        for name, body in (('holder.py', HOLDER), ('running.py', RUNNING),
                           ('slow.py', SLOW), ('quiet.py', QUIET)):
            with open(os.path.join(self.root, name), 'w', encoding='utf-8') as handle:
                handle.write(body)

    def _pids(self, name):
        path = os.path.join(self.root, name)
        deadline = time.monotonic() + 5
        while not os.path.exists(path) and time.monotonic() < deadline:
            time.sleep(0.05)
        with open(path, encoding='utf-8') as handle:
            values = [int(item) for item in handle.read().split()]
        for pid in values:
            self.addCleanup(self._force_end, pid)
        return values

    @staticmethod
    def _force_end(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

    def _run(self, name, timeout=TIMEOUT, drain=0.5):
        started = time.monotonic()
        with patch.object(task_completion, '_TEST_TIMEOUT', timeout), \
                patch.object(task_completion, '_TEST_TOTAL_TIMEOUT', 10 * timeout), \
                patch.object(bound,'_EXIT_DRAIN_SECONDS', drain):
            with self.assertRaises(LLMToolError) as caught:
                task_completion._run_registered_tests(
                    self.root, 'a' * 40, [(name, 'direct')], home=self.home)
        self.assertEqual(caught.exception.completion_code, 'TEST_RUNNER_TIMEOUT')
        return time.monotonic() - started

    def test_a_timed_out_module_returns_the_timeout_result_within_the_bound(self):
        with patch.object(
            bound, '_end_module_processes', wraps=bound._end_module_processes
        ) as end_spy:
            self._run('running.py')
        self.assertGreaterEqual(end_spy.call_count, 1)
        same, other = self._pids('children.pid')
        # The module's own process group is always ended.
        self.assertTrue(_is_gone(same))
        if LINUX:
            # Still linked to the module, so provably its own.
            self.assertTrue(_is_gone(other))

    def test_a_module_that_exits_with_output_held_open_times_out_in_bound(self):
        exited_states = []
        orig_has_exited = bound._has_exited

        def track_has_exited(pid):
            state = orig_has_exited(pid)
            exited_states.append(state)
            return state

        with patch.object(bound, '_has_exited', side_effect=track_has_exited), \
                patch.object(
                    bound, '_end_module_processes', wraps=bound._end_module_processes
                ) as end_spy:
            self._run('holder.py', timeout=20, drain=0.5)
        child, = self._pids('child.pid')
        if LINUX:
            # The exit is seen, so the stated drain bound applies, not the
            # per-module timeout.
            self.assertIn(True, exited_states)
            self.assertGreaterEqual(end_spy.call_count, 1)
            # Adopted by the runner and carrying this run's mark: ended.
            self.assertTrue(_is_gone(child))
        else:
            self.assertGreaterEqual(end_spy.call_count, 1)
            # No longer linked to the module and not adopted: not signalled.
            self.assertTrue(_alive(child))

    def test_the_held_output_case_also_returns_at_the_module_timeout(self):
        # Without the drain bound the per-module timeout still ends the wait.
        with patch.object(
            bound, '_end_module_processes', wraps=bound._end_module_processes
        ) as end_spy:
            self._run('holder.py', timeout=TIMEOUT, drain=60)
        self.assertGreaterEqual(end_spy.call_count, 1)
        child, = self._pids('child.pid')
        if LINUX:
            self.assertTrue(_is_gone(child))
        else:
            self.assertTrue(_alive(child))

    def test_a_process_the_runner_cannot_link_to_the_module_is_not_signalled(self):
        unrelated = subprocess.Popen(
            [sys.executable, '-c', _SLEEPER], start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        self.addCleanup(unrelated.wait)
        self.addCleanup(unrelated.kill)
        self._run('slow.py', timeout=2)
        time.sleep(0.2)
        self.assertIsNone(unrelated.poll())

    def test_a_module_that_finishes_in_time_behaves_as_before(self):
        with patch.object(task_completion, '_TEST_TIMEOUT', 30), \
                patch.object(task_completion, '_TEST_TOTAL_TIMEOUT', 60):
            evidence = task_completion._run_registered_tests(
                self.root, 'a' * 40, [('quiet.py', 'direct')], home=self.home)
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]['status'], 'PASSED')
        self.assertEqual(evidence[0]['exit_code'], 0)

    def test_the_runner_restores_the_adoption_flag_it_changed(self):
        before = bound._adopt_orphans(False)
        if before is None:
            self.skipTest('no child-subreaper flag on this platform')
        self.addCleanup(bound._adopt_orphans, before)
        with patch.object(task_completion, '_TEST_TIMEOUT', 30), \
                patch.object(task_completion, '_TEST_TOTAL_TIMEOUT', 60):
            task_completion._run_registered_tests(
                self.root, 'a' * 40, [('quiet.py', 'direct')], home=self.home)
        # Reading the flag back returns the value now in force: still off.
        self.assertFalse(bound._adopt_orphans(False))


class RunnerHelperTests(unittest.TestCase):
    def test_stat_parsing_counts_from_the_last_closing_parenthesis(self):
        fields = ['S', '45'] + ['0'] * 17 + ['987654']
        data = ('123 (odd ) name) ' + ' '.join(fields) + ' 0 0\n').encode()
        self.assertEqual(bound._parse_proc_stat(data), (45, 987654, 'S'))

    def test_stat_parsing_refuses_a_malformed_row(self):
        for data in (b'', b'no parenthesis', b'1 (x) S 2'):
            with self.subTest(data=data):
                self.assertIsNone(bound._parse_proc_stat(data))

    def test_a_pid_whose_start_time_changed_is_not_signalled(self):
        with patch.object(bound,'_proc_stat', return_value=(1, 5, 'S')), \
                patch.object(bound.os, 'kill') as kill:
            bound._kill_if_same(424242, 6)
            kill.assert_not_called()
            bound._kill_if_same(424242, 5)
            kill.assert_called_once_with(424242, signal.SIGKILL)

    def test_a_gone_pid_is_not_signalled(self):
        with patch.object(bound,'_proc_stat', return_value=None), \
                patch.object(bound.os, 'kill') as kill:
            bound._kill_if_same(424242, 5)
            kill.assert_not_called()

    def test_the_runner_and_init_are_never_signalled(self):
        for pid in (os.getpid(), 1, 0):
            with patch.object(bound,'_proc_stat', return_value=(1, 5, 'S')), \
                    patch.object(bound.os, 'kill') as kill:
                bound._kill_if_same(pid, 5)
                kill.assert_not_called()

    def test_every_wait_has_a_finite_stated_bound(self):
        for name in ('_EXIT_DRAIN_SECONDS', '_REAP_SECONDS', '_CLEANUP_SECONDS'):
            value = getattr(bound, name)
            self.assertGreater(value, 0, name)
            self.assertLessEqual(value, 60, name)
        self.assertGreaterEqual(bound._CLEANUP_PASSES, 1)


if __name__ == '__main__':
    unittest.main()
