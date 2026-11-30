"""#1019: the gw-agent availability probe passes only through the finish tool.

Runs the real probe call, route validation and availability record on a temporary
TaskStore. run_route is replaced by the real API Agent Gateway loop and tool
executor with a scripted model, so no gateway or model is called. The screener,
audit log and workspace are in-memory stand-ins. All values are synthetic.
"""

import copy
import io
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
GATEWAY_ROOT = ROOT.parent / 'api-agent-gateway'
for path in (ROOT, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

# The gateway root is on the path only while its modules are imported.
sys.path.insert(0, str(GATEWAY_ROOT))
try:
    from api_agent_gateway import agent as gateway_agent  # noqa: E402
    from api_agent_gateway.tools import ToolExecutor  # noqa: E402
finally:
    sys.path.remove(str(GATEWAY_ROOT))

from llmtool import task_completion  # noqa: E402
from llmtool import task_submission_cli  # noqa: E402
from llmtool import worker_availability as wa  # noqa: E402
from llmtool import worker_dispatch  # noqa: E402
from llmtool.developer_routes import load_route_config  # noqa: E402
from llmtool.task_store import TaskStore  # noqa: E402

import review_trust_fixture  # noqa: E402
import worker_policy_fixture  # noqa: E402

BUDGET_REASON = 'GW_AGENT_BUDGET_EXCEEDED'
SUMMARY = 'gw-agent probe ok'


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _tool_call(name, arguments, call_id='call-1'):
    return {'id': call_id, 'type': 'function',
            'function': {'name': name, 'arguments': json.dumps(arguments)}}


def _finish_reply(status='done'):
    return {'role': 'assistant', 'content': None, 'tool_calls': [
        _tool_call('finish', {'summary': SUMMARY, 'status': status})]}


class _ScriptedModel:
    """Answers every gateway request with the same synthetic message."""

    def __init__(self, message):
        self.message = message
        self.bodies = []

    def call(self, data, timeout):
        self.bodies.append(json.loads(data))
        calls = self.message.get('tool_calls')
        return SimpleNamespace(
            served_model='gw', message=copy.deepcopy(self.message),
            usage={'input_tokens': 1, 'output_tokens': 1},
            finish_reason='tool_calls' if calls else 'stop')


class GwProbeFinishTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        worker_policy_fixture.install(self)
        self.store = TaskStore(base / 'tasks')

        package = base / 'gateway-package'
        package.mkdir(mode=0o700)
        (package / 'api_agent_gateway').mkdir(mode=0o700)
        self.route_config = load_route_config()['routes']['gw-agent']
        self.route_config['package_path'] = str(package)

        self.model = None
        self.requests = []
        self.outcomes = []
        self.reads = []
        allowed = worker_dispatch.PolicyDecision(
            'gw-agent', True, 'OWNER_POLICY_ALLOWED', '0' * 64)
        gateway = {'base_url': 'http://gateway.invalid', 'model': 'gw',
                   'max_output_tokens': 16384}
        snapshot = SimpleNamespace(root=str(base), head='a' * 40, branch='task-branch')
        for patcher in (
                patch.object(worker_dispatch, 'evaluate', return_value=allowed),
                patch.object(task_submission_cli, 'load_route_config',
                             side_effect=lambda: {'routes': {
                                 'gw-agent': copy.deepcopy(self.route_config)}}),
                patch.object(task_submission_cli.gateway_profiles, 'load_gateway_profile',
                             return_value=gateway),
                patch.object(task_submission_cli, 'trust', SimpleNamespace(
                    load_trust=lambda: SimpleNamespace(canonical_root=str(base)))),
                patch.object(task_completion, 'collect_git_snapshot', return_value=snapshot),
                patch.object(task_submission_cli, 'for_platform', return_value=object()),
                patch.object(task_submission_cli, 'cleanup_audit_copies'),
                patch.object(task_submission_cli, 'run_route', side_effect=self._run_gateway)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _read_text(self, path):
        self.reads.append(path)
        return path, 'synthetic line\n'

    def _run_gateway(self, route, request, **_kwargs):
        """Drive the real gateway loop for the probe task with the scripted model."""
        route.validate_request(copy.deepcopy(request))
        self.requests.append(copy.deepcopy(request))
        task = SimpleNamespace(**copy.deepcopy(request['task']))
        profile = SimpleNamespace(
            model='gw', tool_choice='auto', request_extra={}, max_length_retries=0,
            max_output_tokens=route.profile['max_output_tokens'],
            context_cap_tokens=route.profile['context_cap_tokens'],
            timeout_seconds=request['timeout'])
        screener = SimpleNamespace(
            obj=lambda value: (value, 0), text=lambda value: (value, 0),
            residual=lambda _value: False)
        loop = gateway_agent.AgentLoop(
            task=task, profile=profile,
            executor=ToolExecutor(SimpleNamespace(read_text=self._read_text),
                                  task.budgets['max_tool_result_bytes']),
            adapter=self.model,
            audit=SimpleNamespace(append=lambda *_args, **_fields: None),
            screener=screener, history=gateway_agent.new_history(task),
            clock=lambda: 0.0, persist=lambda _history: None)
        outcome = loop.run()
        self.outcomes.append(outcome)
        return SimpleNamespace(status=outcome.status)

    def _hold(self):
        wa.record_gw_agent_failure(self.store, 'infrastructure', task_id='1' * 32)
        self.assertEqual(wa.gw_agent_refusal(self.store),
                         'WORKER_GW_AGENT_UNAVAILABLE')
        return self.store.get_worker_observations()['gw-agent']

    def _probe(self, message):
        self.model = _ScriptedModel(message)
        output = io.StringIO()
        code = task_submission_cli.run_task_gw_agent_probe(
            Namespace(json=True), store=self.store, stdout=output)
        return code, json.loads(output.getvalue())

    def _assert_held(self, before):
        self.assertEqual(self.store.get_worker_observations()['gw-agent'], before)
        self.assertEqual(wa.gw_agent_refusal(self.store),
                         'WORKER_GW_AGENT_UNAVAILABLE')

    def test_one_finish_call_passes_in_one_turn_and_clears_the_hold(self):
        self._hold()
        code, report = self._probe(_finish_reply())
        self.assertEqual(code, 0)
        self.assertEqual(report['status'], 'PASS')
        self.assertTrue(report['provider_call'])
        self.assertEqual(len(self.model.bodies), 1)
        outcome = self.outcomes[0]
        self.assertEqual((outcome.status, outcome.code, outcome.turns), ('DONE', None, 1))
        self.assertEqual((outcome.summary, outcome.changed_paths), (SUMMARY, []))
        self.assertEqual(self.reads, [])
        self.assertIsNone(wa.gw_agent_refusal(self.store))

    def test_model_is_told_to_call_only_finish_with_the_narrow_scope(self):
        self._probe(_finish_reply())
        task = self.requests[0]['task']
        self.assertIn('Call only the finish tool, exactly once', task['goal'])
        self.assertIn(f'summary "{SUMMARY}"', task['goal'])
        self.assertIn('No other tool is allowed.', task['goal'])
        self.assertEqual(task['acceptance'], ['The only tool call is one finish call.'])
        self.assertIn(task['goal'], self.requests[0]['prompt'])
        sent = self.model.bodies[0]['messages'][1]['content']
        self.assertIn(task['goal'], sent)
        self.assertEqual(task['budgets']['max_turns'], 1)
        self.assertEqual(task['data_class'], 'synthetic')
        self.assertEqual((task['read_paths'], task['write_paths']), (['README.md'], []))
        self.assertEqual(self.requests[0]['write_paths'], [])

    def test_text_only_reply_fails_with_the_budget_reason_and_keeps_the_hold(self):
        before = self._hold()
        code, report = self._probe({'role': 'assistant', 'content': 'OK'})
        self.assertEqual(code, 1)
        self.assertEqual((report['status'], report['reason']), ('FAIL', BUDGET_REASON))
        self.assertEqual(len(self.model.bodies), 1)
        self.assertEqual((self.outcomes[0].status, self.outcomes[0].code),
                         ('BUDGET_EXCEEDED', 'TURN_BUDGET_EXCEEDED'))
        self._assert_held(before)

    def test_another_tool_call_fails_with_the_budget_reason_and_keeps_the_hold(self):
        before = self._hold()
        code, report = self._probe({'role': 'assistant', 'content': None, 'tool_calls': [
            _tool_call('read_file', {'path': 'README.md'})]})
        self.assertEqual(code, 1)
        self.assertEqual((report['status'], report['reason']), ('FAIL', BUDGET_REASON))
        self.assertEqual(len(self.model.bodies), 1)
        self.assertEqual(self.reads, ['README.md'])
        self.assertEqual((self.outcomes[0].status, self.outcomes[0].code),
                         ('BUDGET_EXCEEDED', 'TURN_BUDGET_EXCEEDED'))
        self._assert_held(before)

    def test_blocked_finish_is_not_a_pass_and_keeps_the_hold(self):
        before = self._hold()
        code, report = self._probe(_finish_reply('blocked'))
        self.assertEqual(code, 1)
        self.assertEqual((report['status'], report['reason']), ('FAIL', 'unknown'))
        self.assertEqual(self.outcomes[0].code, 'MODEL_REPORTED_BLOCKED')
        self._assert_held(before)


if __name__ == '__main__':
    unittest.main()
