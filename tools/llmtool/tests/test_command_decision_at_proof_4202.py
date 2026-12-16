"""Local command decisions use the proof of the run about to launch."""

from copy import deepcopy
import inspect
import json
from pathlib import Path
import unittest
from unittest import mock

from llmtool import place_run
from llmtool.developer_routes import base

from test_developer_route_contract import FakeBoundary, FakeRoute
import test_developer_route_gw_agent as gateway
import test_gw_agent_commands_request_4202 as commands
import test_place_run as places


class DecisionTests(places._LocalCase):
    def setUp(self):
        super().setUp()
        self.events = mock.Mock()
        self.boundary = FakeBoundary()
        self.route = FakeRoute({})
        for obj, name in ((self.boundary, 'verify'), (self.route, 'prepare_files'),
                          (self.route, 'build_env'), (self.route, 'build_argv')):
            wrapped = mock.Mock(wraps=getattr(obj, name))
            setattr(obj, name, wrapped)
            self.events.attach_mock(wrapped, name)
        self.events.runner.return_value = (0, b'output', b'')

    def run_fake(self):
        request = self.route_request(model='fake-model', effort='low')
        request.pop('timeout')
        return base.run_route(
            self.route, request, gate=lambda: True, boundary=self.boundary,
            snapshot=places._tree_snapshot, runner=self.events.runner,
            command_decision=self.events.decide, on_launch=self.events.launch)

    def test_off_once_after_verification_with_an_isolated_proof(self):
        seen = []

        def decide(proof):
            seen.append(deepcopy(proof))
            proof['verified'] = False
            proof['probes'].append('changed')
            return 'off'

        self.events.decide.side_effect = decide
        result = self.run_fake()
        expected = {'verified': True, 'policy_sha256': 'a' * 64, 'probes': []}
        self.assertEqual(seen, [expected])
        self.assertEqual(result.boundary, expected)
        self.assertEqual([call[0] for call in self.events.method_calls],
                         ['verify', 'decide', 'prepare_files', 'build_env',
                          'build_argv', 'launch', 'runner'])

    def test_failed_proof_checks_skip_decision(self):
        for verified, digest in ((False, 'a'), (True, 'b')):
            self.boundary.verify.return_value = dict(verified=verified, policy_sha256=digest * 64)
            with self.assertRaises(base.RouteError) as caught:
                self.run_fake()
            self.assertEqual(caught.exception.code, 'BLOCKED_WRITE_ISOLATION')
        self.events.decide.assert_not_called()
        self.events.runner.assert_not_called()

    def test_refusals_stop_before_files_and_remove_private_directory(self):
        for answer, code in (
                ('PLACE_CANNOT_CONFINE_COMMANDS', 'PLACE_CANNOT_CONFINE_COMMANDS'),
                ('on', 'COMMANDS_UNSUPPORTED'),
                (base.RouteError('COMMAND_RECORD_UNAVAILABLE'), 'COMMAND_RECORD_UNAVAILABLE'),
                (ValueError(), 'COMMAND_DECISION_FAILED'),
                ('maybe', 'COMMAND_DECISION_FAILED'), (True, 'COMMAND_DECISION_FAILED')):
            with self.subTest(code=code, answer=answer):
                self.events.reset_mock()
                self.events.decide.side_effect = [answer]
                with self.assertRaises(base.RouteError) as caught:
                    self.run_fake()
                self.assertEqual(caught.exception.code, code)
                self.assertEqual([call[0] for call in self.events.method_calls], ['verify', 'decide'])
                self.assertFalse(Path(self.boundary.verify.call_args.args[2][-1]).exists())

    def test_local_refusal_is_not_launched(self):
        original, request = self.local(self.events.runner)
        executor = place_run.LocalExecutor(
            route=original.route, route_request=original.route_request,
            gate=original.gate, boundary=self.boundary, snapshot=original.snapshot,
            runner=self.events.runner, on_launch=self.events.launch,
            command_decision=lambda proof: 'PLACE_CANNOT_CONFINE_COMMANDS')
        record = place_run.run(request, executor)
        self.assertEqual(record['launch_state'], place_run.NOT_LAUNCHED)
        self.assertEqual(record['code'], 'PLACE_CANNOT_CONFINE_COMMANDS')
        self.events.launch.assert_not_called()
        self.events.runner.assert_not_called()
        self.assertFalse(Path(self.boundary.verify.call_args.args[2][-1]).exists())

    def test_claude_argv_and_output_handling_are_per_run(self):
        entry = mock.Mock(wraps=base.run_route)
        runner = mock.Mock(wraps=places._claude_runner())
        executor, request = self.local(runner, run_route=entry)
        original = deepcopy(executor.route_request)
        for answer in ('on', None, 'off'):
            with self.subTest(answer=answer):
                executor.command_decision = None if answer is None else lambda proof: answer
                record = place_run.run(request, executor)
                self.assertTrue(record['ok'], record['code'])
                if answer is None:
                    self.assertNotIn('command_decision', entry.call_args.kwargs)
                tools = ['--tools', 'Read,Edit,Write,Glob,Grep']
                if answer == 'on':
                    tools = ['--tools', 'Read,Edit,Write,Glob,Grep,Bash', '--allowedTools', 'Bash']
                self.assertEqual(runner.call_args.args[0], [
                    '/local/bin/claude', '-p', '--output-format', 'stream-json', '--verbose',
                    '--model', places.MODEL, '--effort', 'medium', '--no-session-persistence',
                    '--restricted', *tools, '--permission-mode', 'acceptEdits',
                    '--permission-prompts', 'none', '--strict-mcp-config', '--', 'hello'])
                self.assertEqual(executor.route.run_commands(), [] if answer == 'on' else None)
                self.assertEqual(executor.route_request, original)
                self.assertNotIn('remote_command_tool', entry.call_args.args[1])


class GatewayTests(unittest.TestCase):
    def test_task_file_and_caller_task(self):
        fixture = commands.CommandsRequestTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        request = fixture.request()
        request['task'].pop('findings')
        original = deepcopy(request)
        git = mock.Mock(branch='main', head=commands.HEAD, clean=True)
        written = []

        def runner(argv, cwd, env, timeout):
            written.append(Path(argv[argv.index('--task-file') + 1]).read_bytes())
            raise base.RouteError('FIXTURE_STOP')

        for answer in ('on', None, 'off'):
            kwargs = {} if answer is None else {'command_decision': lambda proof: answer}
            with self.subTest(answer=answer), mock.patch.object(
                    base.task_completion, 'collect_git_snapshot', return_value=git), mock.patch.object(
                    base, '_git_status_paths', return_value=()):
                with self.assertRaises(base.RouteError) as caught:
                    base.run_route(fixture.route, request, gate=lambda: True, runner=runner,
                                   boundary=gateway.Boundary(), snapshot=places._tree_snapshot,
                                   **kwargs)
                self.assertEqual(caught.exception.code, 'FIXTURE_STOP')
                expected = fixture.task(**({'allow_commands': True} if answer == 'on' else {}))
                self.assertEqual(written[-1], json.dumps(
                    expected, sort_keys=True, separators=(',', ':')).encode() + b'\n')
                self.assertEqual(request, original)


class RemoteTests(places._PreparedCase):
    def test_remote_has_no_command_decision(self):
        self.assertNotIn('command_decision', inspect.signature(place_run.PreparedExecutor).parameters)
        remote = mock.Mock(return_value=places._remote_ok())
        self.placed(self._fresh_host('proof.example'), None, None, run_remote=remote)
        remote.assert_called_once()
        self.assertNotIn('command_decision', remote.call_args.kwargs)
