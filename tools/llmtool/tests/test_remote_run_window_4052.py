"""#4052: the time an EC2 run may take follows the number of modules it runs.

The values handed to the host and to the SSH call are pinned; nothing is timed.
"""

import contextlib
import json
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from llmtool import ec2_test_line, remote_test, repair_policy
from llmtool.errors import LLMToolError

_SHA = 'a' * 40
_CONFIG = {'host': 'ec2.example', 'user': 'runner', 'repo_path': '/srv/repo',
           'python': '/usr/bin/python3'}
_LIMITS = dict(remote_test_module_timeout_seconds=180,
               remote_test_total_timeout_seconds=540,
               remote_test_call_margin_seconds=60,
               remote_test_work_reserve_seconds=60)


class RunWindowTests(unittest.TestCase):
    @contextlib.contextmanager
    def _policy(self, **values):
        data = {key: 1 for key in repair_policy.POLICY_KEYS}
        data.update(_LIMITS, schema_version=1)
        data.update(values)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'policy.json'
            path.write_text(json.dumps(data), encoding='utf-8')
            with mock.patch.object(repair_policy, 'policy_path', return_value=path), \
                    mock.patch.object(remote_test, '_ssh_timeout', return_value=1800):
                yield

    def _run(self, count, **policy):
        """Run the Task route; return [(module word, total word, call)] and budgets."""
        modules = tuple(f'test_m{index:04d}' for index in range(count))
        task = {'task_id': '1' * 32, 'run_id': '2' * 32,
                'pm_session_id': 'pm-' + '3' * 32, 'developer': {},
                'completion': {'evidence': {'common_dir': '/repo/.git',
                                            'result': {'result_head': _SHA}}},
                'remote_test_receipts': []}
        store = mock.Mock()
        store.get.return_value = task
        sent, budgets = [], []

        def transport(argv, script, timeout):
            self.assertEqual(argv[-count:], list(modules))
            sent.append((*map(int, argv[-count - 2:-count]), timeout))
            raise OSError('offline')

        def line(session, *, send, budget, **kwargs):
            budgets.append(budget)
            return ec2_test_line.RAN, session(send)

        with self._policy(**policy), \
                mock.patch.object(remote_test, 'read_d6_registration',
                                  return_value=mock.Mock(result_sha=_SHA)), \
                mock.patch.object(remote_test, 'remote_required_modules',
                                  return_value=frozenset(modules)), \
                mock.patch.object(remote_test, '_select_host',
                                  return_value=('ec2-1', _CONFIG)), \
                mock.patch.object(remote_test, '_record_outcome',
                                  return_value={'result': 'UNAVAILABLE'}), \
                mock.patch.object(ec2_test_line, 'run_in_line', side_effect=line):
            try:
                remote_test.run_remote_test(
                    task['task_id'], executor_task='d6-task', sha=_SHA,
                    ref='refs/pull/1/head', modules=modules, store=store,
                    transport=transport)
            except LLMToolError as error:
                return str(error), sent, budgets
        return None, sent, budgets

    def test_a_run_of_nearly_every_module_has_time_for_all_of_them(self):
        error, sent, budgets = self._run(920)
        self.assertIsNone(error)
        [(module, total, call)] = sent
        # Every module, and what the policy total leaves one module for set-up.
        self.assertEqual((module, total, call),
                         (180, 920 * 180 + (540 - 180), 920 * 180 + 360 + 60))
        self.assertEqual(budgets, [call])

    def test_the_call_outlasts_the_run_by_the_margin_at_every_size(self):
        with self._policy():
            for count in range(1, 1025):
                call, module, total = remote_test._run_limits(count)
                self.assertGreaterEqual(total, count * module + 60, count)
                self.assertGreaterEqual(call, total + 60, count)

    def test_a_changed_policy_value_changes_the_result(self):
        for changed, expected in (
                ({'remote_test_module_timeout_seconds': 200}, (200, 540 + 19 * 200, 60)),
                ({'remote_test_total_timeout_seconds': 600}, (180, 600 + 19 * 180, 60)),
                ({'remote_test_call_margin_seconds': 90}, (180, 540 + 19 * 180, 90))):
            with self.subTest(changed=changed):
                module, total, margin = expected
                self.assertEqual(self._run(20, **changed)[1],
                                 [(module, total, total + margin)])

    def test_a_changed_reserve_changes_the_run_and_reaches_the_host(self):
        with self._policy(remote_test_work_reserve_seconds=90):
            self.assertEqual(remote_test._run_limits(5), (1800, 180, 5 * 180 + 90))
            argv = remote_test._ssh_argv(_CONFIG, _SHA, _SHA, ('test_m',), 180, 990)
        self.assertEqual(argv[-4:], ['180', '990', '90', 'test_m'])
        # The host program's own first lines, up to its deadlines.
        script = remote_test._REMOTE_SCRIPT
        head = script[script.index('if len(sys.argv)'):script.index('def failure_excerpt')]
        for words, reserve in ((['90', 'test_m'], 90), (['test_m'], 60)):
            with self.subTest(words=words):
                state = {'re': re, 'sys': mock.Mock(argv=['-', *argv[8:14], *words]),
                         'time': mock.Mock(), 'datetime': datetime, 'timezone': timezone}
                state['sys'].exit.side_effect = SystemExit
                state['time'].monotonic.return_value = 1000
                exec(compile(head, '<host program>', 'exec'), state)
                self.assertEqual((state['work_deadline'], state['deadline'], state['mods']),
                                 (1990 - reserve, 1990, ['test_m']))

    def test_a_small_selection_is_as_on_main(self):
        for count, total in ((1, 540), (2, 540), (3, 600), (5, 960), (9, 1680)):
            with self.subTest(count=count):
                self.assertEqual(self._run(count)[1:], ([(180, total, 1800)], [1800]))

    def test_a_policy_that_cannot_be_honoured_is_refused_before_any_connection(self):
        for changed in ({'remote_test_module_timeout_seconds': 481},
                        {'remote_test_work_reserve_seconds': 361},
                        {'remote_test_call_margin_seconds': 1260}):
            with self.subTest(changed=changed):
                error, sent, budgets = self._run(10, **changed)
                self.assertTrue(error.startswith('REMOTE_TEST_TIMEOUT_INVALID'), error)
                self.assertEqual((sent, budgets), ([], []))

    def test_a_total_the_host_would_refuse_is_refused(self):
        with self._policy(), self.assertRaises(LLMToolError) as caught:
            remote_test._run_limits(10 ** 8)
        self.assertTrue(str(caught.exception).startswith('REMOTE_TEST_TIMEOUT_INVALID'))


if __name__ == '__main__':
    unittest.main()
