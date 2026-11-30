"""#1019: the gw-agent availability probe must fit one gateway turn.

Runs the real probe call, route validation and availability record on a temporary
TaskStore. run_route is replaced, so no gateway is called. All values are
synthetic.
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
for path in (ROOT, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from llmtool import task_completion  # noqa: E402
from llmtool import task_submission_cli  # noqa: E402
from llmtool import worker_availability as wa  # noqa: E402
from llmtool import worker_dispatch  # noqa: E402
from llmtool.developer_routes import RouteError, load_route_config  # noqa: E402
from llmtool.task_store import TaskStore  # noqa: E402

import review_trust_fixture  # noqa: E402
import worker_policy_fixture  # noqa: E402

BUDGET_REASON = 'GW_AGENT_BUDGET_EXCEEDED'
ROUTE_BUDGET_FIELDS = ('max_input_tokens', 'max_output_tokens',
                       'max_tool_result_bytes', 'max_sent_bytes')


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


class GwProbeBudgetTests(unittest.TestCase):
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

        self.requests = []
        self.gateway_error = None
        self.gateway_status = 'DONE'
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
                patch.object(task_submission_cli, 'run_route', side_effect=self._gateway)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _gateway(self, route, request, **_kwargs):
        """A stand-in gateway: refuses a budget too small for one full turn."""
        route.validate_request(copy.deepcopy(request))
        self.requests.append(copy.deepcopy(request))
        if self.gateway_error is not None:
            raise self.gateway_error
        budgets = request['task']['budgets']
        profile = route.profile
        if (budgets['max_output_tokens'] < profile['max_output_tokens'] or
                budgets['max_input_tokens'] < profile['context_cap_tokens']):
            raise RouteError(BUDGET_REASON)
        return SimpleNamespace(status=self.gateway_status)

    def _hold(self):
        wa.record_gw_agent_failure(self.store, 'infrastructure', task_id='1' * 32)
        self.assertEqual(wa.gw_agent_refusal(self.store),
                         'WORKER_GW_AGENT_UNAVAILABLE')

    def _probe(self):
        output = io.StringIO()
        code = task_submission_cli.run_task_gw_agent_probe(
            Namespace(json=True), store=self.store, stdout=output)
        return code, json.loads(output.getvalue())

    def test_working_gateway_passes_and_clears_the_infrastructure_hold(self):
        self._hold()
        code, report = self._probe()
        self.assertEqual(code, 0)
        self.assertEqual(report['status'], 'PASS')
        self.assertEqual((report['tcp'], report['auth'], report['inference']),
                         ('PASS', 'PASS', 'PASS'))
        self.assertTrue(report['provider_call'])
        self.assertEqual(len(self.requests), 1)
        self.assertIsNone(wa.gw_agent_refusal(self.store))

    def test_budgets_come_from_the_route_and_the_task_stays_minimal(self):
        self._probe()
        request = self.requests[0]
        task = request['task']
        expected = {field: self.route_config['budgets'][field]
                    for field in ROUTE_BUDGET_FIELDS}
        expected.update(max_turns=1, max_wall_seconds=120)
        self.assertEqual(task['budgets'], expected)
        profile = self.route_config['profile']
        self.assertGreaterEqual(task['budgets']['max_input_tokens'],
                                profile['context_cap_tokens'])
        self.assertGreaterEqual(task['budgets']['max_output_tokens'],
                                profile['max_output_tokens'])
        self.assertEqual(
            task['goal'],
            'Call only the finish tool, exactly once, with status "done" and summary '
            '"gw-agent probe ok". No other tool is allowed. Do not answer with text only.')
        self.assertEqual(task['data_class'], 'synthetic')
        self.assertEqual((task['read_paths'], task['write_paths']), (['README.md'], []))
        self.assertEqual(request['write_paths'], [])
        self.assertEqual(request['timeout'], 120)

    def test_budgets_follow_a_changed_route_configuration(self):
        changed = {'max_input_tokens': 300000, 'max_output_tokens': 70000,
                   'max_tool_result_bytes': 131072, 'max_sent_bytes': 8388608}
        self.route_config['budgets'].update(changed)
        self._probe()
        budgets = self.requests[0]['task']['budgets']
        self.assertEqual({field: budgets[field] for field in ROUTE_BUDGET_FIELDS}, changed)
        self.assertEqual(budgets['max_turns'], 1)

    def test_budget_exceeded_has_its_own_reason_and_keeps_the_hold(self):
        self._hold()
        before = self.store.get_worker_observations()['gw-agent']
        for gateway_code in ('TURN_BUDGET_EXCEEDED', 'INPUT_TOKEN_BUDGET_EXCEEDED',
                             'OUTPUT_TOKEN_BUDGET_EXCEEDED', 'WALL_TIME_EXCEEDED'):
            with self.subTest(gateway_code=gateway_code):
                self.gateway_error = RouteError(
                    BUDGET_REASON, facts={'gateway_code': gateway_code})
                code, report = self._probe()
                self.assertEqual(code, 1)
                self.assertEqual(report['status'], 'FAIL')
                self.assertEqual(report['reason'], BUDGET_REASON)
                self.assertEqual(
                    (report['tcp'], report['auth'], report['inference']),
                    ('UNKNOWN', 'UNKNOWN', 'UNKNOWN'))
                self.assertTrue(report['provider_call'])
                self.assertEqual(self.store.get_worker_observations()['gw-agent'], before)
                self.assertEqual(wa.gw_agent_refusal(self.store),
                                 'WORKER_GW_AGENT_UNAVAILABLE')

    def test_returned_budget_status_is_never_a_pass(self):
        self._hold()
        self.gateway_status = 'BUDGET_EXCEEDED'
        code, report = self._probe()
        self.assertEqual(code, 1)
        self.assertEqual((report['status'], report['reason']), ('FAIL', BUDGET_REASON))
        self.assertEqual(wa.gw_agent_refusal(self.store),
                         'WORKER_GW_AGENT_UNAVAILABLE')

    def test_real_outages_are_still_infrastructure_failures(self):
        class _ServerError(Exception):
            status_code = 503

        outages = (ConnectionError('synthetic connection failure'), _ServerError(),
                   TimeoutError('synthetic timeout'), RouteError('GW_AGENT_TIMEOUT'))
        for outage in outages:
            with self.subTest(outage=type(outage).__name__):
                self.gateway_error = outage
                code, report = self._probe()
                self.assertEqual(code, 1)
                self.assertEqual(report['status'], 'FAIL')
                self.assertEqual(report['reason'], 'infrastructure')
                self.assertEqual(report['tcp'], 'FAIL')
                self.assertEqual(wa.gw_agent_refusal(self.store),
                                 'WORKER_GW_AGENT_UNAVAILABLE')


if __name__ == '__main__':
    unittest.main()
