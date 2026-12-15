"""Local Developer launches through the shared mechanism, with CLI stand-ins."""

from unittest.mock import patch

from llmtool import opencode_direct_developer as opencode
from llmtool import place_run
from llmtool.developer_routes import base, resolve_route_max_diff_bytes, resolve_route_max_task_paths

import test_opencode_delivery_boundary as delivery
import test_remote_claude_route_wiring_3718 as claude

setUpModule = claude.setUpModule
tearDownModule = claude.tearDownModule


class LocalCallerTests(claude._TmpCase):
    def _check(self, mechanism, route, timeout, prompt_limit, stdout_limit, stderr_limit):
        mechanism.assert_called_once()
        request, executor = mechanism.call_args.args
        self.assertIsInstance(executor, place_run.LocalExecutor)
        self.assertEqual(executor.kind, place_run.EXECUTOR_LOCAL)
        self.assertEqual((request.route, request.role), (route, route + '-developer'))
        self.assertEqual(request.bounds, {
            'wall_seconds': timeout, 'prompt_bytes': prompt_limit,
            'stdout_bytes': stdout_limit, 'stderr_bytes': stderr_limit,
            'changed_entries': resolve_route_max_task_paths(route),
            'changed_bytes': resolve_route_max_diff_bytes(route),
        })
        return request

    def test_local_claude(self):
        calls = []
        task = claude._Run(self.tmp, route_runner=claude._local_runner(calls))
        with patch.object(place_run, 'run', wraps=place_run.run) as mechanism:
            self.assertEqual(task.run(), 0)
        request = self._check(mechanism, 'claude', task.developer['timeout_seconds'],
                              base.DEFAULT_CLAUDE_MAX_PROMPT_BYTES,
                              base.MAX_STDOUT_BYTES, base.MAX_STDERR_BYTES)
        sent, kwargs = calls[0]
        self.assertEqual(request.prompt, sent['prompt'])
        self.assertEqual(kwargs['max_stdout_bytes'], base.MAX_STDOUT_BYTES)
        self.assertEqual(kwargs['max_stderr_bytes'], base.MAX_STDERR_BYTES)
        self.assertEqual(task.developer['state'], 'DEVELOPER_RESPONDED')

    def test_local_claude_unexpected_error_reaches_delegate(self):
        calls = []
        task = claude._Run(self.tmp, route_runner=claude._local_runner(
            calls, error=OSError('fixture failure')))
        self.assertEqual(task.run(), 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(task.developer['state'], 'BLOCKED')
        self.assertEqual(task.developer['error_code'], 'CLAUDE_RESULT_UNKNOWN')

    def test_local_opencode_keeps_its_pipe_and_larger_stdout_limit(self):
        fixture = delivery.OpenCodeDeliveryBoundaryTests()
        self.addCleanup(fixture.doCleanups)
        source = delivery.FAKE_OPENCODE_SOURCE.replace(
            "'fixture done'", "'short line ' * 600000")
        with patch.object(delivery, 'FAKE_OPENCODE_SOURCE', source):
            fixture.setUp()
        with patch.object(place_run, 'run', wraps=place_run.run) as mechanism:
            result = fixture._run('complete', None)
        request = self._check(mechanism, 'opencode', 30, opencode.resolved_max_prompt_bytes(),
                              opencode.MAX_OUTPUT_BYTES, opencode.MAX_STDERR_BYTES)
        self.assertEqual(request.prompt, delivery.PAYLOAD)
        self.assertEqual((fixture.scripts / 'received.bin').read_bytes(), delivery.PAYLOAD)
        self.assertEqual(fixture.deliveries, [len(delivery.PAYLOAD)])
        self.assertEqual(len(fixture.launches), 1)
        self.assertGreater(len(result.text), base.MAX_STDOUT_BYTES)
        self.assertLess(len(result.text), opencode.MAX_OUTPUT_BYTES)
        self.assertEqual(result.cleanup_status, 'CONFIRMED')
