"""#3745: the whole-run remote test limit follows the number of modules.

For N modules the whole-run limit handed to the host program is
max(policy value, min(N * per-module limit + reserve, largest fitting value)),
where the largest fitting value keeps total + margin strictly below the SSH
timeout (EC2) or is part A's timeout ceiling (local backend). The SSH timeout
and the EC2 line budget do not change with N.
"""

import contextlib
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from llmtool import ec2_test_line, local_check_runner, remote_test, repair_policy
from llmtool.errors import LLMToolError

_SHA = 'a' * 40
_CONFIG = {
    'host': 'ec2.example',
    'user': 'runner',
    'repo_path': '/srv/repo',
    'python': '/usr/bin/python3',
}
_RESERVE = remote_test._REMOTE_WORK_RESERVE_SECONDS
_MARGIN = remote_test._REMOTE_SSH_TIMEOUT_MARGIN_SECONDS


def _modules(count):
    return tuple(f'test_m{index:02d}' for index in range(1, count + 1))


class _PolicyMixin:
    def setUp(self):
        super().setUp()
        # #3920 (security v91 F2): runs wait in the real EC2 line; its files
        # live under a temporary state directory, never the user's own.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        line_state = mock.patch.dict('os.environ', {'XDG_STATE_HOME': temp.name})
        line_state.start()
        self.addCleanup(line_state.stop)

    @staticmethod
    def _policy(**values):
        data = {key: 1 for key in repair_policy.POLICY_KEYS}
        data['schema_version'] = 1
        data.update(values)
        return data

    @contextlib.contextmanager
    def _policy_file(self, **values):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'policy.json'
            path.write_text(json.dumps(self._policy(**values)), encoding='utf-8')
            with mock.patch.object(repair_policy, 'policy_path', return_value=path):
                yield path


class WholeRunLimitRuleTests(_PolicyMixin, unittest.TestCase):
    """The EC2 value from _remote_test_timeouts for small, edge and large N."""

    def _timeouts(self, count, ssh_timeout=1800, **policy):
        with self._policy_file(**policy), mock.patch.object(
                remote_test, '_ssh_timeout', return_value=ssh_timeout):
            return remote_test._remote_test_timeouts(module_count=count)

    def test_the_defaults_are_the_ones_this_rule_is_built_on(self):
        self.assertEqual((_RESERVE, _MARGIN), (60, 60))
        self.assertEqual((180, 540), (
            repair_policy.REMOTE_TEST_MODULE_TIMEOUT_SECONDS,
            repair_policy.REMOTE_TEST_TOTAL_TIMEOUT_SECONDS))

    def test_a_small_run_gets_the_policy_value(self):
        # 1 * 180 + 60 = 240 and 2 * 180 + 60 = 420 are below the policy 540.
        for count in (1, 2):
            with self.subTest(count=count):
                self.assertEqual((180, 540), self._timeouts(count))

    def test_a_larger_run_gets_every_module_plus_the_reserve(self):
        for count, expected in ((3, 600), (5, 960), (9, 1680)):
            with self.subTest(count=count):
                self.assertEqual((180, expected), self._timeouts(count))
                self.assertEqual(expected, count * 180 + _RESERVE)

    def test_the_edge_n_fits_exactly_and_the_next_n_is_capped(self):
        # SSH 1741: the largest total with total + 60 < 1741 is 1680 = 9 * 180 + 60.
        self.assertEqual((180, 1680), self._timeouts(9, ssh_timeout=1741))
        self.assertEqual((180, 1680), self._timeouts(10, ssh_timeout=1741))

    def test_a_run_beyond_what_fits_gets_the_largest_fitting_value(self):
        # SSH 1800: 10 * 180 + 60 = 1860 does not fit; 1739 + 60 < 1800 does.
        for count in (10, 30, 1024):
            with self.subTest(count=count):
                module, total = self._timeouts(count)
                self.assertEqual((180, 1739), (module, total))
                self.assertLess(total + _MARGIN, 1800)
                self.assertGreaterEqual(total + _MARGIN + 1, 1800)

    def test_a_fractional_ssh_timeout_still_gives_a_whole_fitting_value(self):
        self.assertEqual((180, 1740), self._timeouts(30, ssh_timeout=1800.5))

    def test_the_value_is_never_below_the_policy_value(self):
        for count in (1, 2, 3, 10, 30):
            with self.subTest(count=count):
                self.assertGreaterEqual(self._timeouts(count)[1], 540)

    def test_a_larger_policy_value_is_kept(self):
        policy = dict(remote_test_module_timeout_seconds=180,
                      remote_test_total_timeout_seconds=900)
        # 3 * 180 + 60 = 600 is below the policy 900.
        self.assertEqual((180, 900), self._timeouts(3, **policy))
        # 5 * 180 + 60 = 960 is above it.
        self.assertEqual((180, 960), self._timeouts(5, **policy))

    def test_a_configured_module_limit_drives_the_value(self):
        policy = dict(remote_test_module_timeout_seconds=300,
                      remote_test_total_timeout_seconds=900)
        self.assertEqual((300, 900), self._timeouts(2, **policy))
        self.assertEqual((300, 1260), self._timeouts(4, **policy))
        self.assertEqual((300, 1739), self._timeouts(6, **policy))

    def test_the_default_count_is_one_module(self):
        with self._policy_file(), mock.patch.object(
                remote_test, '_ssh_timeout', return_value=1800):
            self.assertEqual((180, 540), remote_test._remote_test_timeouts())
            self.assertEqual((180, 540), remote_test._remote_test_timeouts(1800))

    def test_invalid_policy_combinations_are_still_refused_for_any_n(self):
        cases = (
            (dict(remote_test_module_timeout_seconds=481,
                  remote_test_total_timeout_seconds=540), 1800),
            (dict(remote_test_module_timeout_seconds=1,
                  remote_test_total_timeout_seconds=60), 1800),
            (dict(remote_test_module_timeout_seconds=180,
                  remote_test_total_timeout_seconds=540), 540 + _MARGIN),
        )
        for policy, ssh_timeout in cases:
            for count in (1, 30):
                with self.subTest(policy=policy, ssh=ssh_timeout, count=count):
                    with self.assertRaises(LLMToolError) as caught:
                        self._timeouts(count, ssh_timeout=ssh_timeout, **policy)
                    self.assertTrue(str(caught.exception).startswith(
                        'REMOTE_TEST_TIMEOUT_INVALID'))


class TaskRouteTests(_PolicyMixin, unittest.TestCase):
    """run_remote_test hands the N-based value to the host program."""

    def _task(self, modules):
        return {
            'task_id': '1' * 32, 'run_id': '2' * 32,
            'pm_session_id': 'pm-' + '3' * 32,
            'developer': {'read_paths': [f'tools/llmtool/tests/{m}.py' for m in modules],
                          'write_paths': []},
            'completion': {'evidence': {'common_dir': '/repo/.git',
                                        'result': {'result_head': _SHA}}},
            'remote_test_receipts': [],
        }

    def _run(self, modules, transport, ssh_timeout=1800, **policy):
        task = self._task(modules)
        store = mock.Mock()
        store.get.return_value = task
        store.append_remote_test_receipt.side_effect = lambda task_id, receipt: receipt
        recorded = []
        budgets = []
        real_line = ec2_test_line.run_in_line

        def record(store_, task_id, task_, **kwargs):
            recorded.append(kwargs)
            return dict(kwargs)

        def line(*args, **kwargs):
            budgets.append(kwargs.get('budget'))
            return real_line(*args, **kwargs)

        with self._policy_file(**policy), \
                mock.patch.object(remote_test, '_ssh_timeout', return_value=ssh_timeout), \
                mock.patch.object(remote_test, 'read_d6_registration',
                                  return_value=mock.Mock(result_sha=_SHA)), \
                mock.patch.object(remote_test, 'remote_required_modules',
                                  return_value=frozenset(modules)), \
                mock.patch.object(remote_test, '_config', return_value=_CONFIG), \
                mock.patch.object(remote_test, '_record_outcome', side_effect=record), \
                mock.patch.object(ec2_test_line, 'run_in_line', side_effect=line):
            result = remote_test.run_remote_test(
                task['task_id'], executor_task='d6-task', sha=_SHA,
                ref='refs/pull/1/head', modules=modules, store=store,
                transport=transport)
        return result, recorded, budgets

    def test_the_host_program_gets_the_n_based_value_in_the_same_argv(self):
        for count, expected in ((1, 540), (5, 960), (30, 1739)):
            sent = []

            def transport(argv, script, timeout):
                sent.append((argv, script, timeout))
                raise OSError('offline')

            modules = _modules(count)
            with self.subTest(count=count):
                result, _, budgets = self._run(modules, transport)
                self.assertEqual((result['result'], result['code']),
                                 ('UNAVAILABLE', 'SSH_UNAVAILABLE'))
                [(argv, script, timeout)] = sent
                self.assertEqual(argv, remote_test._ssh_argv(
                    _CONFIG, _SHA, 'refs/pull/1/head', modules, 180, expected))
                self.assertEqual(['180', str(expected), *modules],
                                 argv[-(count + 2):])
                self.assertIs(script, remote_test._REMOTE_SCRIPT)
                # The SSH timeout and the EC2 line budget do not change with N.
                self.assertEqual(timeout, 1800)
                self.assertEqual(budgets, [1800])

    def test_an_invalid_policy_is_refused_before_any_connection(self):
        def transport(*args):
            self.fail('transport called')

        with self.assertRaises(LLMToolError) as caught:
            self._run(_modules(5), transport,
                      remote_test_module_timeout_seconds=481,
                      remote_test_total_timeout_seconds=540)
        self.assertTrue(str(caught.exception).startswith('REMOTE_TEST_TIMEOUT_INVALID'))

    @staticmethod
    def _script_part(start, end):
        script = remote_test._REMOTE_SCRIPT
        first = script.index(start)
        last = script.index(end, first) + len(end)
        return textwrap.dedent(script[first:last])

    def _host_module_loop(self, argv, over_limit):
        """Run the host program's own module loop with the argv words it is given.

        Only the per-module command is replaced: the module named ``over_limit``
        gives exit code 124, which is what the host program's
        ``/usr/bin/timeout`` wrapper returns when a module exceeds its own limit.
        """
        source = '\n'.join((
            self._script_part('def final_line(lines):', '"final":final}\n'),
            self._script_part('def mark(name):', '{total}\\n")\n    sys.stderr.flush()\n'),
            self._script_part('            stage="tests"; mark("tests")\n',
                              'result="PASS"; code=0\n')))
        sha, ref, repo, python, ml, tl, *mods = argv[8:]
        limits = []

        def nobody_run(work, command, limit=None, env=None, cleanup=False, **kw):
            module = command[-1][:-len('.py')]
            limits.append((module, limit))
            if module == over_limit:
                return subprocess.CompletedProcess(command, 124, stdout=b'', stderr=b'')
            return subprocess.CompletedProcess(
                command, 0, stdout=b'',
                stderr=b'.\n' + b'-' * 70 + b'\nRan 1 test in 0.001s\n\nOK\n')

        state = {'re': re, 'sys': sys, 'subprocess': subprocess, 'mods': mods,
                 'ml': ml, 'work': '/srv/work', 'nobody_run': nobody_run,
                 'stage': 'package', 'log': b'', 'finals': [], 'failures': [],
                 'module_results': [], 'failed_outputs': [], 'ran': 0,
                 'result': 'FAIL', 'code': 1}
        markers = io.StringIO()
        with contextlib.redirect_stderr(markers):
            exec(compile(source, '<host module loop>', 'exec'), state)
        return state, limits, markers.getvalue()

    def test_a_module_over_its_own_limit_still_ends_as_timeout_with_its_diagnostic(self):
        modules = _modules(3)
        seen = {}

        def transport(argv, script, timeout):
            self.assertIs(script, remote_test._REMOTE_SCRIPT)
            state, limits, markers = self._host_module_loop(argv, over_limit='test_m02')
            seen.update(argv=argv, limits=limits, markers=markers, timeout=timeout)
            log = state['log']
            receipt = {
                'result': state['result'], 'exit_code': state['code'],
                'source_sha': _SHA, 'tree': 'b' * 40, 'fetch_head': _SHA,
                'modules': list(modules), 'identity': {'uid': 1000},
                'started_at': '2026-12-07T00:00:00Z', 'ended_at': '2026-12-07T00:06:00Z',
                'elapsed_s': 360.0, 'ran_total': state['ran'], 'final': state['finals'],
                'failures': state['failures'][:10], 'log_bytes': len(log),
                'log_sha256': hashlib.sha256(log).hexdigest(),
                'remote_log_path': '/tmp/llmtool-remote-log.Ab12/remote-test.log',
                'failure_excerpt': '', 'module_results': state['module_results'],
            }
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps(receipt).encode(),
                stderr=('LLMTOOL_REMOTE_PHASE:workspace\n' + markers).encode())

        with mock.patch.object(remote_test, 'record_remote_test_event') as event:
            result, recorded, _ = self._run(modules, transport)

        # The whole-run limit for 3 modules is 3 * 180 + 60; it did not end the run.
        self.assertEqual(['180', '600', *modules], seen['argv'][-5:])
        self.assertEqual(seen['timeout'], 1800)
        # Module 1 passed inside its limit, module 2 exceeded it and the loop stopped.
        self.assertEqual(seen['limits'], [('test_m01', 180), ('test_m02', 180)])
        self.assertEqual(seen['markers'], 'LLMTOOL_REMOTE_PHASE:tests\n'
                         'LLMTOOL_REMOTE_MODULE:1/3\nLLMTOOL_REMOTE_MODULE:2/3\n')
        # The saved receipt is TIMEOUT and names the module that exceeded its limit.
        self.assertEqual(recorded, [])
        event.assert_called_once()
        self.assertEqual((result['result'], result['exit_code']), ('TIMEOUT', 124))
        self.assertEqual(result['failures'], ['test_m02'])
        self.assertEqual(result['final'], ['OK', 'NO_FINAL'])
        self.assertEqual([entry['module'] for entry in result['module_results']],
                         ['test_m01', 'test_m02'])
        self.assertEqual(result['ran_total'], 1)
        # The phase and module markers the loop wrote give the existing diagnostic.
        self.assertEqual(remote_test._ssh_timeout_diagnostic(
            subprocess.TimeoutExpired(seen['argv'], 1800,
                                      stderr=('LLMTOOL_REMOTE_PHASE:workspace\n' +
                                              seen['markers']).encode()),
            module_count=3), {
            'phase': 'TESTS', 'stage': 'TESTS', 'module_stage': 'STARTED',
            'module_ordinal': 2, 'module_total': 3})

    def test_a_whole_session_timeout_still_records_its_phase_and_module_diagnostic(self):
        stderr = (b'LLMTOOL_REMOTE_PHASE:workspace\nLLMTOOL_REMOTE_PHASE:tests\n'
                  b'LLMTOOL_REMOTE_MODULE:1/3\nLLMTOOL_REMOTE_MODULE:2/3\n')

        def transport(argv, script, timeout):
            raise subprocess.TimeoutExpired(argv, timeout, output=None, stderr=stderr)

        result, recorded, _ = self._run(_modules(3), transport)
        self.assertEqual((result['result'], result['code']), ('TIMEOUT', 'SSH_TIMEOUT'))
        self.assertEqual(recorded[-1]['diagnostic'], {
            'phase': 'TESTS', 'stage': 'TESTS', 'module_stage': 'STARTED',
            'module_ordinal': 2, 'module_total': 3})


class IncidentRouteTests(_PolicyMixin, unittest.TestCase):
    """run_incident_remote_test takes the value by the same rule."""

    @contextlib.contextmanager
    def _admission(self, modules):
        from llmtool import main_incident_store as incident_store
        record = {'outcome': incident_store.OPEN, 'record_sha256': 'f' * 64}
        with mock.patch.object(incident_store, 'get', return_value=record), \
                mock.patch.object(incident_store, 'admitted_shas', return_value={_SHA}), \
                mock.patch.object(incident_store, 'failing_modules',
                                  return_value=set(modules)), \
                mock.patch.object(incident_store, 'append_remote_test',
                                  return_value={'record_sha256': 'e' * 64}), \
                mock.patch.object(remote_test, '_config', return_value=_CONFIG):
            yield

    def _run(self, modules, transport, **policy):
        budgets = []
        real_line = ec2_test_line.run_in_line

        def line(*args, **kwargs):
            budgets.append(kwargs.get('budget'))
            return real_line(*args, **kwargs)

        with self._policy_file(**policy), \
                mock.patch.object(remote_test, '_ssh_timeout', return_value=1800), \
                mock.patch.object(ec2_test_line, 'run_in_line', side_effect=line), \
                self._admission(modules):
            result = remote_test.run_incident_remote_test(
                'mi-' + 'a' * 40, sha=_SHA, modules=modules, transport=transport)
        return result, budgets

    def test_the_incident_call_gets_the_n_based_value(self):
        for count, expected in ((1, 540), (2, 540), (5, 960), (8, 1500)):
            sent = []

            def transport(argv, script, timeout):
                sent.append((argv, timeout))
                raise OSError('offline')

            modules = _modules(count)
            with self.subTest(count=count):
                result, budgets = self._run(modules, transport)
                self.assertEqual((result['result'], result['code']),
                                 ('UNAVAILABLE', 'SSH_UNAVAILABLE'))
                [(argv, timeout)] = sent
                self.assertEqual(argv, remote_test._ssh_argv(
                    _CONFIG, _SHA, _SHA, modules, 180, expected))
                self.assertEqual(timeout, 1800)
                self.assertEqual(budgets, [1800])

    def test_the_incident_call_caps_at_the_largest_fitting_value(self):
        sent = []

        def transport(argv, script, timeout):
            sent.append(argv)
            raise OSError('offline')

        modules = _modules(8)
        self._run(modules, transport, remote_test_module_timeout_seconds=300,
                  remote_test_total_timeout_seconds=900)
        self.assertEqual(sent, [remote_test._ssh_argv(
            _CONFIG, _SHA, _SHA, modules, 300, 1739)])

    def test_the_incident_call_refuses_an_invalid_policy_before_any_connection(self):
        def transport(*args):
            self.fail('transport called')

        result, budgets = self._run(_modules(5), transport,
                                    remote_test_module_timeout_seconds=481,
                                    remote_test_total_timeout_seconds=540)
        self.assertEqual(result['result'], 'ADMISSION_DENIED')
        self.assertEqual(result['code'], remote_test.INCIDENT_CONFIG_INVALID)
        self.assertEqual(budgets, [])


class LocalBackendTests(_PolicyMixin, unittest.TestCase):
    """The local backend takes the whole-run value by the same rule."""

    def test_local_timeouts_follow_the_number_of_modules(self):
        ceiling = int(local_check_runner.MAX_TIMEOUT_SECONDS)
        self.assertEqual(3600, ceiling)
        with self._policy_file():
            for count, expected in ((1, 540), (2, 540), (3, 600), (5, 960),
                                    (19, 3480), (20, 3600), (30, 3600)):
                with self.subTest(count=count):
                    self.assertEqual((180, expected),
                                     remote_test._local_test_timeouts(count))
            self.assertEqual((180, 540), remote_test._local_test_timeouts())

    def test_local_keeps_a_larger_policy_value(self):
        with self._policy_file(remote_test_module_timeout_seconds=180,
                               remote_test_total_timeout_seconds=900):
            self.assertEqual((180, 900), remote_test._local_test_timeouts(3))
            self.assertEqual((180, 960), remote_test._local_test_timeouts(5))

    def test_local_and_ec2_agree_while_both_fit(self):
        with self._policy_file(), mock.patch.object(
                remote_test, '_ssh_timeout', return_value=1800):
            for count in (1, 2, 3, 5, 9):
                with self.subTest(count=count):
                    self.assertEqual(remote_test._remote_test_timeouts(module_count=count),
                                     remote_test._local_test_timeouts(count))

    def test_run_local_hands_the_n_based_value_to_the_check(self):
        calls = []

        def check(root, sha, argv, *, timeout_seconds, max_output_bytes, runner):
            calls.append((list(argv), timeout_seconds))
            raise RuntimeError('stop here')

        modules = _modules(5)
        registration = mock.Mock(root='/srv/d6-root')
        with self._policy_file(), mock.patch.object(
                remote_test, '_record_outcome',
                side_effect=lambda *a, **k: {'result': k['result'], 'code': k['code']}):
            result = remote_test._run_local(
                mock.Mock(), '1' * 32, {'run_id': '2' * 32}, 'd6-task', _SHA,
                modules, registration, check)
        self.assertEqual(result['result'], 'UNKNOWN')
        [(argv, timeout_seconds)] = calls
        self.assertEqual(timeout_seconds, 960)
        # The host program and its argument order are unchanged.
        self.assertEqual(argv[1:3], ['-I', '-c'])
        self.assertIs(argv[3], remote_test._LOCAL_DRIVER)
        self.assertEqual(argv[4:], ['180', *modules])


if __name__ == '__main__':
    unittest.main()
