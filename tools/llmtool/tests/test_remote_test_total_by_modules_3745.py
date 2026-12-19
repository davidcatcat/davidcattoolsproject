"""#4275 supersedes #3745. Every module shares the session deadline."""

import contextlib
import hashlib
import io
import json
import os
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
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        home = Path(temp_dir.name)
        state_home = home / 'state'
        config_home = home / 'config'
        state_home.mkdir(mode=0o700)
        config_home.mkdir(mode=0o700)
        env_patch = mock.patch.dict(
            os.environ,
            {
                'HOME': str(home),
                'XDG_STATE_HOME': str(state_home),
                'XDG_CONFIG_HOME': str(config_home),
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)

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

    def test_small_and_large_runs_use_all_available_room(self):
        self.assertEqual((_RESERVE, _MARGIN), (60, 60))
        for count in (1, 5, 30, 1024):
            with self.subTest(count=count):
                self.assertEqual((None, 1739), self._timeouts(count))
                self.assertEqual((None, 1680), self._timeouts(count, ssh_timeout=1741))
                self.assertEqual((None, 1740), self._timeouts(count, ssh_timeout=1800.5))
                self.assertEqual((None, 1739), self._timeouts(
                    count, remote_test_total_timeout_seconds=900))

    def test_invalid_policy_combinations_are_still_refused_for_any_n(self):
        cases = (
            (dict(remote_test_total_timeout_seconds=60), 1800),
            (dict(remote_test_total_timeout_seconds=540), 540 + _MARGIN),
        )
        for policy, ssh_timeout in cases:
            for count in (1, 30):
                with self.subTest(policy=policy, ssh=ssh_timeout, count=count):
                    with self.assertRaises(LLMToolError) as caught:
                        self._timeouts(count, ssh_timeout=ssh_timeout, **policy)
                    self.assertTrue(str(caught.exception).startswith(
                        'REMOTE_TEST_TIMEOUT_INVALID'))


class TaskRouteTests(_PolicyMixin, unittest.TestCase):
    """run_remote_test hands the session budget to the host program."""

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
                mock.patch.object(remote_test, '_select_host',
                                  return_value=('ec2-1', _CONFIG)), \
                mock.patch.object(remote_test, '_record_outcome', side_effect=record), \
                mock.patch.object(ec2_test_line, 'run_in_line', side_effect=line):
            result = remote_test.run_remote_test(
                task['task_id'], executor_task='d6-task', sha=_SHA,
                ref='refs/pull/1/head', modules=modules, store=store,
                transport=transport)
        return result, recorded, budgets

    def test_the_host_program_gets_the_session_budget_in_the_same_argv(self):
        for count in (1, 5, 8, 30):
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
                    _CONFIG, _SHA, 'refs/pull/1/head', modules, None, 1739))
                self.assertEqual(['1739', *modules],
                                 argv[-(count + 1):])
                self.assertIs(script, remote_test._REMOTE_SCRIPT)
                # The SSH timeout and the EC2 line budget do not change with N.
                self.assertEqual(timeout, 1800)
                self.assertEqual(budgets, [1800])

    def test_an_invalid_policy_is_refused_before_any_connection(self):
        def transport(*args):
            self.fail('transport called')

        with self.assertRaises(LLMToolError) as caught:
            self._run(_modules(5), transport,
                      remote_test_total_timeout_seconds=60)
        self.assertTrue(str(caught.exception).startswith('REMOTE_TEST_TIMEOUT_INVALID'))

    @staticmethod
    def _script_part(start, end):
        script = remote_test._REMOTE_SCRIPT
        first = script.index(start)
        last = script.index(end, first) + len(end)
        return textwrap.dedent(script[first:last])

    def _host_module_loop(self, argv, over_limit):
        """Run the host program's own module loop with the argv words it is given.

        Simulate a session timeout while the named module is running.
        """
        source = '\n'.join((
            self._script_part('def final_line(lines):', '"final":final}\n'),
            self._script_part('def mark(name):', '{total}\\n")\n    sys.stderr.flush()\n'),
            self._script_part('            stage="tests"; mark("tests")\n',
                              'result="PASS"; code=0\n')))
        sha, ref, repo, python, tl, *mods = argv[8:]
        limits = []

        def nobody_run(work, command, limit=None, env=None, cleanup=False, **kw):
            module = command[command.index('-p') + 1][:-len('.py')]
            limits.append((module, limit))
            if module == over_limit:
                return subprocess.CompletedProcess(command, 124, stdout=b'', stderr=b'')
            return subprocess.CompletedProcess(
                command, 0, stdout=b'',
                stderr=b'.\n' + b'-' * 70 + b'\nRan 1 test in 0.001s\n\nOK\n')

        state = {'re': re, 'sys': sys, 'subprocess': subprocess, 'mods': mods,
                 'work': '/srv/work', 'nobody_run': nobody_run,
                 'stage': 'package', 'log': b'', 'finals': [], 'failures': [],
                 'module_results': [], 'failed_outputs': [], 'ran': 0,
                 'result': 'FAIL', 'code': 1}
        markers = io.StringIO()
        with contextlib.redirect_stderr(markers):
            exec(compile(source, '<host module loop>', 'exec'), state)
        return state, limits, markers.getvalue()

    def test_session_timeout_records_the_active_module(self):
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

        self.assertEqual(['1739', *modules], seen['argv'][-4:])
        self.assertEqual(seen['timeout'], 1800)
        self.assertEqual(seen['limits'], [('test_m01', None), ('test_m02', None)])
        self.assertEqual(seen['markers'], 'LLMTOOL_REMOTE_PHASE:tests\n'
                         'LLMTOOL_REMOTE_MODULE:1/3\nLLMTOOL_REMOTE_MODULE:2/3\n')
        # The saved receipt is TIMEOUT and names the active module.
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
                mock.patch.object(remote_test, '_select_host',
                                  return_value=('ec2-1', _CONFIG)):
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

    def test_the_incident_call_gets_the_session_budget(self):
        # Incident admission allows up to eight modules. TaskRouteTests covers 30.
        for count in (1, 2, 5, 8):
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
                    _CONFIG, _SHA, _SHA, modules, None, 1739))
                self.assertEqual(timeout, 1800)
                self.assertEqual(budgets, [1800])

    def test_the_incident_call_caps_at_the_largest_fitting_value(self):
        sent = []

        def transport(argv, script, timeout):
            sent.append(argv)
            raise OSError('offline')

        modules = _modules(8)
        self._run(modules, transport, remote_test_total_timeout_seconds=900)
        self.assertEqual(sent, [remote_test._ssh_argv(
            _CONFIG, _SHA, _SHA, modules, None, 1739)])

    def test_the_incident_call_refuses_an_invalid_policy_before_any_connection(self):
        def transport(*args):
            self.fail('transport called')

        result, budgets = self._run(_modules(5), transport,
                                    remote_test_total_timeout_seconds=60)
        self.assertEqual(result['result'], 'ADMISSION_DENIED')
        self.assertEqual(result['code'], remote_test.INCIDENT_CONFIG_INVALID)
        self.assertEqual(budgets, [])


class LocalBackendTests(_PolicyMixin, unittest.TestCase):
    """The local backend takes the whole-run value by the same rule."""

    def test_local_uses_the_runner_ceiling_with_cleanup_room(self):
        ceiling = int(local_check_runner.MAX_TIMEOUT_SECONDS)
        self.assertEqual((ceiling - _RESERVE, ceiling), remote_test._local_test_timeouts())

    def test_run_local_hands_the_session_budget_to_the_check(self):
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
        self.assertEqual(timeout_seconds, 3600)
        # The host program and its argument order are unchanged.
        self.assertEqual(argv[1:3], ['-I', '-c'])
        self.assertIs(argv[3], remote_test._LOCAL_DRIVER)
        self.assertEqual(argv[4:], ['3540', *modules])


if __name__ == '__main__':
    unittest.main()
