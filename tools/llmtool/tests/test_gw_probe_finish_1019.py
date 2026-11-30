"""#1019: the gw-agent availability probe passes only through the finish tool.

Runs the real probe call, route validation and availability record on a temporary
TaskStore. run_route is replaced by the repository's own gateway agent loop and
tool executor with a scripted in-process model reply, so no gateway is called.
All values are synthetic.

Extra read-only tool calls in the same turn as finish still pass: the probe task
has no write paths, one public read path, and a pass means availability only.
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

# Only for these imports: the gateway directory must not stay on the test path.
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
from llmtool.developer_routes import RouteError, load_route_config  # noqa: E402
from llmtool.task_store import TaskStore  # noqa: E402

import review_trust_fixture  # noqa: E402
import worker_policy_fixture  # noqa: E402

HELD = 'WORKER_GW_AGENT_UNAVAILABLE'
INSTRUCTION = ('Call the finish tool once with status "done" and summary "OK". '
               'Call no other tool.')


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _tool_call(call_id, name, arguments):
    return {'id': call_id, 'type': 'function',
            'function': {'name': name, 'arguments': json.dumps(arguments)}}


def _finish(status='done', call_id='call-finish'):
    return _tool_call(call_id, 'finish', {'summary': 'OK', 'status': status})


def _read(call_id='call-read'):
    return _tool_call(call_id, 'read_file', {'path': 'README.md'})


class _Workspace:
    """Serves the probe's one read path from memory."""

    def __init__(self):
        self.reads = []

    def read_text(self, path):
        self.reads.append(path)
        return path, 'synthetic readme line\n'


class _Screener:
    """Pass-through: screening is not what these tests decide."""

    def obj(self, value):
        return value, 0

    def text(self, value):
        return value, 0

    def residual(self, _value):
        return False


class _Adapter:
    """Returns the same scripted assistant message for every model call."""

    def __init__(self, message):
        self.message = message
        self.calls = 0

    def call(self, _data, timeout):
        self.calls += 1
        return SimpleNamespace(
            served_model='synthetic-model', message=copy.deepcopy(self.message),
            usage=None,
            finish_reason='tool_calls' if self.message.get('tool_calls') else 'stop')


class GwProbeFinishTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        worker_policy_fixture.install(self)
        self.store = TaskStore(self.base / 'tasks')

        package = self.base / 'gateway-package'
        package.mkdir(mode=0o700)
        (package / 'api_agent_gateway').mkdir(mode=0o700)
        self.route_config = load_route_config()['routes']['gw-agent']
        self.route_config['package_path'] = str(package)

        self.requests = []
        self.outcomes = []
        self.reply = {'role': 'assistant', 'content': None, 'tool_calls': [_finish()]}
        self.adapter = None
        self.workspace = None
        self.gateway_error = None
        self.returned_status = None
        self.raise_refusal = False
        allowed = worker_dispatch.PolicyDecision(
            'gw-agent', True, 'OWNER_POLICY_ALLOWED', '0' * 64)
        gateway = {'base_url': 'http://gateway.invalid', 'model': 'gw',
                   'max_output_tokens': 16384}
        snapshot = SimpleNamespace(
            root=str(self.base), head='a' * 40, branch='task-branch')
        for patcher in (
                patch.object(worker_dispatch, 'evaluate', return_value=allowed),
                patch.object(task_submission_cli, 'load_route_config',
                             side_effect=lambda: {'routes': {
                                 'gw-agent': copy.deepcopy(self.route_config)}}),
                patch.object(task_submission_cli.gateway_profiles, 'load_gateway_profile',
                             return_value=gateway),
                patch.object(task_submission_cli, 'trust', SimpleNamespace(
                    load_trust=lambda: SimpleNamespace(
                        canonical_root=str(self.base)))),
                patch.object(task_completion, 'collect_git_snapshot', return_value=snapshot),
                patch.object(task_submission_cli, 'for_platform', return_value=object()),
                patch.object(task_submission_cli, 'cleanup_audit_copies'),
                patch.object(task_submission_cli, 'run_route', side_effect=self._gateway)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _gateway(self, route, request, **_kwargs):
        """Run the probe's own task through the gateway agent loop in process."""
        route.validate_request(copy.deepcopy(request))
        self.requests.append(copy.deepcopy(request))
        if self.gateway_error is not None:
            raise self.gateway_error
        if self.returned_status is not None:
            return SimpleNamespace(status=self.returned_status)
        task = SimpleNamespace(**copy.deepcopy(request['task']))
        profile = SimpleNamespace(
            model='synthetic-model', tool_choice='auto', request_extra={},
            context_cap_tokens=100000, max_output_tokens=1000,
            timeout_seconds=60, max_length_retries=0)
        self.adapter = _Adapter(self.reply)
        self.workspace = _Workspace()
        outcome = gateway_agent.AgentLoop(
            task=task, profile=profile,
            executor=ToolExecutor(self.workspace,
                                  task.budgets['max_tool_result_bytes']),
            adapter=self.adapter,
            audit=SimpleNamespace(append=lambda *_args, **_fields: None),
            screener=_Screener(), history=gateway_agent.new_history(task),
            clock=lambda: 0.0, persist=lambda _history: None).run()
        self.outcomes.append(outcome)
        if self.raise_refusal:
            raise RouteError('GW_AGENT_' + outcome.status,
                             facts={'gateway_code': outcome.code})
        return SimpleNamespace(status=outcome.status)

    def _calls(self, *calls):
        self.reply = {'role': 'assistant', 'content': None, 'tool_calls': list(calls)}

    def _hold(self):
        wa.record_gw_agent_failure(self.store, 'infrastructure', task_id='1' * 32)
        self.assertEqual(wa.gw_agent_refusal(self.store), HELD)
        return self.store.get_worker_observations()['gw-agent']

    def _probe(self):
        output = io.StringIO()
        code = task_submission_cli.run_task_gw_agent_probe(
            Namespace(json=True), store=self.store, stdout=output)
        return code, json.loads(output.getvalue())

    def _assert_pass(self):
        self._hold()
        code, report = self._probe()
        self.assertEqual(code, 0)
        self.assertEqual(report['status'], 'PASS')
        self.assertNotIn('reason', report)
        self.assertEqual((report['tcp'], report['auth'], report['inference']),
                         ('PASS', 'PASS', 'PASS'))
        self.assertEqual((self.outcomes[-1].status, self.outcomes[-1].turns), ('DONE', 1))
        self.assertEqual(self.adapter.calls, 1)
        self.assertIsNone(wa.gw_agent_refusal(self.store))

    def _assert_held(self, reason):
        before = self._hold()
        code, report = self._probe()
        self.assertEqual(code, 1)
        self.assertEqual((report['status'], report['reason']), ('FAIL', reason))
        self.assertEqual((report['tcp'], report['auth'], report['inference']),
                         ('UNKNOWN', 'UNKNOWN', 'UNKNOWN'))
        self.assertTrue(report['provider_call'])
        self.assertEqual(self.store.get_worker_observations()['gw-agent'], before)
        self.assertEqual(wa.gw_agent_refusal(self.store), HELD)

    def test_task_asks_for_one_finish_call_and_stays_minimal(self):
        self._probe()
        request = self.requests[0]
        task = request['task']
        self.assertEqual(task['goal'], INSTRUCTION)
        self.assertEqual(
            task['acceptance'],
            ['The finish tool is called once with status done and summary OK.'])
        self.assertIn(INSTRUCTION, request['prompt'])
        self.assertEqual(task['budgets']['max_turns'], 1)
        self.assertEqual(task['data_class'], 'synthetic')
        self.assertEqual((task['read_paths'], task['write_paths']), (['README.md'], []))
        self.assertEqual((request['read_paths'], request['write_paths']),
                         (['README.md'], []))

    def test_finish_only_passes_and_clears_the_hold(self):
        self._calls(_finish())
        self._assert_pass()
        self.assertEqual(self.workspace.reads, [])

    def test_read_file_and_finish_in_one_turn_passes(self):
        self._calls(_read(), _finish())
        self._assert_pass()
        self.assertEqual(self.workspace.reads, ['README.md'])

    def test_text_only_reply_is_never_a_pass(self):
        self.reply = {'role': 'assistant', 'content': 'OK'}
        self._assert_held('GW_AGENT_BUDGET_EXCEEDED')
        outcome = self.outcomes[-1]
        self.assertEqual((outcome.status, outcome.code),
                         ('BUDGET_EXCEEDED', 'TURN_BUDGET_EXCEEDED'))
        self.assertEqual(self.adapter.calls, 1)

    def test_read_without_finish_is_never_a_pass(self):
        self._calls(_read())
        self._assert_held('GW_AGENT_BUDGET_EXCEEDED')
        self.assertEqual(self.outcomes[-1].code, 'TURN_BUDGET_EXCEEDED')
        self.assertEqual(self.adapter.calls, 1)

    def test_blocked_finish_is_never_a_pass(self):
        self._calls(_finish('blocked'))
        self._assert_held('GW_AGENT_BLOCKED')
        outcome = self.outcomes[-1]
        self.assertEqual((outcome.status, outcome.code),
                         ('BLOCKED', 'MODEL_REPORTED_BLOCKED'))

    def test_refused_blocked_run_reports_the_gateway_code(self):
        self._calls(_finish('blocked'))
        self.raise_refusal = True
        self._assert_held('GW_AGENT_BLOCKED_MODEL_REPORTED_BLOCKED')

    def test_other_non_done_statuses_are_never_a_pass(self):
        for status in ('BLOCKED', 'MODEL_ERROR', 'POLICY_REFUSED', 'BUDGET_EXCEEDED'):
            with self.subTest(status=status):
                self.returned_status = status
                self._assert_held('GW_AGENT_' + status)

    def test_refused_policy_run_keeps_its_reason(self):
        self.gateway_error = RouteError(
            'GW_AGENT_POLICY_REFUSED',
            facts={'gateway_code': 'CONFINEMENT_VIOLATION'})
        self._assert_held('GW_AGENT_POLICY_REFUSED_CONFINEMENT_VIOLATION')

    def test_refused_model_error_keeps_its_reason_and_model_step(self):
        before = self._hold()
        self.gateway_error = RouteError(
            'GW_AGENT_MODEL_ERROR', facts={'gateway_code': 'SYNTHETIC_MODEL_CODE'})
        code, report = self._probe()
        self.assertEqual(code, 1)
        self.assertEqual(
            (report['status'], report['reason'], report['inference']),
            ('FAIL', 'GW_AGENT_MODEL_ERROR_SYNTHETIC_MODEL_CODE', 'FAIL'))
        after = self.store.get_worker_observations()['gw-agent']
        self.assertEqual(after['runtime'], before['runtime'])
        self.assertEqual(after['inference']['status'], 'UNKNOWN')
        self.assertEqual(wa.gw_agent_refusal(self.store), HELD)

    def test_non_code_gateway_text_is_not_reported(self):
        self.gateway_error = RouteError(
            'GW_AGENT_BLOCKED', facts={'gateway_code': 'synthetic free text'})
        self._assert_held('GW_AGENT_BLOCKED')

    def test_outage_classification_is_unchanged(self):
        class _ServerError(Exception):
            status_code = 503

        class _RateError(Exception):
            status_code = 429

        cases = (
            (ConnectionError('synthetic connection failure'), 'infrastructure', 'FAIL'),
            (TimeoutError('synthetic timeout'), 'infrastructure', 'FAIL'),
            (_ServerError(), 'infrastructure', 'FAIL'),
            (RouteError('GW_AGENT_TIMEOUT'), 'infrastructure', 'FAIL'),
            (_RateError(), 'rate_limit', 'UNKNOWN'),
        )
        for index, (error, reason, tcp) in enumerate(cases):
            with self.subTest(error=type(error).__name__):
                self.store = TaskStore(self.base / f'outage-{index}')
                self.gateway_error = error
                code, report = self._probe()
                self.assertEqual(code, 1)
                self.assertEqual(
                    (report['status'], report['reason'], report['tcp']),
                    ('FAIL', reason, tcp))
                self.assertEqual(
                    wa.gw_agent_refusal(self.store),
                    HELD if reason == 'infrastructure'
                    else 'WORKER_GW_AGENT_RATE_LIMITED')


if __name__ == '__main__':
    unittest.main()
