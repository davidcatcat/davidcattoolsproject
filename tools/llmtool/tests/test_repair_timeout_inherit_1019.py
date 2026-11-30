"""#1019: a repair delegate inherits the parent Developer's recorded timeout.

The home LLM session scope digest includes the run wall-time budget, so a
repair of a ROOT dispatched with a non-default timeout resumes the session only
when it runs with that same timeout. All values here are synthetic.
"""

import copy
import io
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import direct_reassignment, review_repair, task_submission_cli
from llmtool.developer_routes import RouteError
from llmtool.developer_routes.gw_agent import (
    _scope_digest,
    open_session_home,
    write_session_binding,
)

import _chain_gate_fixture
import review_trust_fixture
import test_review_repair as repair_fixtures
import worker_policy_fixture

ROOT_ID, REPAIR_ID = '1' * 32, '2' * 32
RUN_ID, CONTRACT = '3' * 32, '4' * 64
SESSION_ID = '5' * 32
HEAD = '6' * 40
EXECUTOR = 'executor-d6'
NON_DEFAULT_TIMEOUT = 1200
ACCEPTANCE = ['Change the synthetic source file.']
REPAIR_ACCEPTANCE = ACCEPTANCE + ['Repair attempt for a synthetic finding.']


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _packet():
    return {
        'task': ROOT_ID, 'pr': 42, 'executor_task': EXECUTOR, 'failed_head': HEAD,
        'version': 1, 'verdict_comment_id': 9, 'findings_count': 1,
        'reviewer_text_excerpt_untrusted_data': 'synthetic finding',
    }


def _pm_task(task_id, acceptance):
    return {
        'schema_version': 2, 'task_id': task_id, 'run_id': RUN_ID,
        'state': 'PM_RESPONDED', 'request': 'synthetic request',
        'response': 'synthetic response',
        'task_binding': {'contract_digest': CONTRACT},
        'pm_assignment': {'route': 'gw-agent', 'risk': 'LOW', 'goal': 'synthetic goal',
                          'acceptance': list(acceptance)},
        'developer': None, 'completion': None,
    }


class _Store:
    """In-memory store holding the ROOT Task and its repair Task."""

    def __init__(self, root, records):
        self.root = root
        self.records = {record['task_id']: record for record in records}

    def task_ids(self):
        return list(self.records)

    def get(self, task_id):
        return copy.deepcopy(self.records[task_id])

    def compare_and_update(self, task_id, *, expected, **updates):
        record = self.records[task_id]
        if any(record.get(key) != value for key, value in expected.items()):
            raise RuntimeError('conflict')
        record.update(copy.deepcopy(updates))
        return copy.deepcopy(record)

    def d6_bind_compare_and_update(self, task_id, *, executor_task_id, expected,
                                   **updates):
        return self.compare_and_update(task_id, expected=expected, **updates)


class HomeLlmRepairTimeoutTests(unittest.TestCase):
    """The real gw-agent delegate and session scope check; the gateway never runs."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        d6 = base / 'd6'
        d6.mkdir()
        self.registration = SimpleNamespace(
            task_id=EXECUTOR, root=str(d6), common_dir=str(d6 / '.git'),
            branch='task-branch', trusted_agent_id='gw-agent-developer',
            session_ref='synthetic session', native_session_id=None)
        snapshot = SimpleNamespace(head=HEAD)
        self.store = _Store(base / 'tasks', [
            _pm_task(ROOT_ID, ACCEPTANCE), _pm_task(REPAIR_ID, REPAIR_ACCEPTANCE)])
        cli = task_submission_cli
        route = SimpleNamespace(validate_profile=lambda model, effort: (model, effort))
        for patcher in (
                patch('llmtool.gw_agent_sessions.sweep_quietly'),
                patch.object(cli.worker_availability, 'gw_agent_refusal', return_value=None),
                patch.object(cli.worker_availability, 'record_gw_agent_failure'),
                patch.object(cli.task_completion, 'validate_task_binding'),
                patch.object(cli, '_delegate_d6_binding',
                             return_value=(self.registration, snapshot)),
                patch.object(cli, '_assignment_paths',
                             return_value=(['src.py'], ['src.py'])),
                patch.object(cli, '_gw_agent_endpoint', return_value=({
                    'type': 'openai-compatible', 'model': 'synthetic-model',
                    'base_url': 'https://gateway.example.invalid'},
                    {'max_tokens': 4096})),
                patch.object(cli, 'installed_gateway_stale', return_value=False),
                patch.object(cli, '_gw_agent_developer_profile',
                             return_value=('synthetic-model', 'low')),
                patch.object(cli, '_model_provenance', return_value={}),
                patch.object(cli, '_remote_receipt_test_policy', return_value='LOCAL'),
                patch.object(cli, '_direct_result_callback', return_value={}),
                patch.object(cli.worker_dispatch, 'authorize_dispatch'),
                patch.object(cli, 'GwAgentRoute', return_value=route),
                patch.object(cli, 'for_platform', return_value=object()),
                patch.object(cli, 'cleanup_audit_copies'),
                patch.object(cli, '_task_view', return_value={}),
                patch.object(cli, '_scope_advice_items', return_value=[]),
                patch.object(review_repair, '_registered_d6',
                             return_value=(self.registration, snapshot)),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO())):
            patcher.__enter__()
            self.addCleanup(patcher.__exit__, None, None, None)
        _chain_gate_fixture.pass_through_chain_gate(self)

    def _runner(self, requests):
        def runner(_route, request, **_kwargs):
            requests.append(copy.deepcopy(
                {key: request[key] for key in ('task', 'timeout', 'session_id')}))
            # The run ends here; only what would reach the gateway is observed.
            raise RouteError('GW_AGENT_MODEL_ERROR')
        return runner

    def _dispatch_root(self, timeout):
        """Dispatch the ROOT and bind its session as a first gateway result does."""
        requests = []
        args = Namespace(
            task_id=ROOT_ID, mode='direct', context_stdin=False, data_class='SYNTHETIC',
            egress_basis='Synthetic test content only.', acceptance=list(ACCEPTANCE),
            selection_source='PM', executor_task=EXECUTOR, read_path=['src.py'],
            write_path=['src.py'], timeout=timeout)
        task_submission_cli.run_task_gw_agent_delegate(
            args, store=self.store, route_runner=self._runner(requests))
        self.assertEqual(len(requests), 1)
        self.assertIsNone(requests[0]['session_id'])
        home = open_session_home(self.store.root, EXECUTOR)
        write_session_binding(
            home, root_task_id=ROOT_ID, executor_task_id=EXECUTOR,
            session_id=SESSION_ID, data_class='SYNTHETIC',
            scope_digest=_scope_digest(requests[0]['task']))
        return requests[0], self.store.get(ROOT_ID)['developer']

    def _repair(self, developer):
        requests = []
        runner = self._runner(requests)
        review_repair._delegate_repair(
            task=self.store.get(REPAIR_ID), developer=developer, packet=_packet(),
            executor_task=EXECUTOR, store=self.store,
            delegate=lambda args, store: task_submission_cli.run_task_gw_agent_delegate(
                args, store=store, route_runner=runner))
        return requests, self.store.get(REPAIR_ID)['developer']

    def _assert_resumed(self, root_request, requests, repair_developer, timeout):
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(request['session_id'], SESSION_ID)
        self.assertEqual(request['task']['task_id'], ROOT_ID)
        self.assertEqual(request['timeout'], timeout)
        self.assertEqual(request['task']['budgets']['max_wall_seconds'], timeout)
        self.assertEqual(_scope_digest(request['task']),
                         _scope_digest(root_request['task']))
        self.assertEqual(repair_developer['timeout_seconds'], timeout)
        self.assertEqual(repair_developer['error_code'],
                         'DEVELOPER_GW_AGENT_MODEL_ERROR')

    def test_non_default_root_timeout_passes_the_session_scope_check(self):
        root_request, developer = self._dispatch_root(NON_DEFAULT_TIMEOUT)
        self.assertEqual(developer['timeout_seconds'], NON_DEFAULT_TIMEOUT)

        requests, repair_developer = self._repair(developer)

        self._assert_resumed(root_request, requests, repair_developer,
                             NON_DEFAULT_TIMEOUT)

    def test_unrecorded_timeout_uses_the_route_default(self):
        default = task_submission_cli._delegate_timeout(Namespace(), 'gw-agent')
        self.assertNotEqual(default, NON_DEFAULT_TIMEOUT)
        root_request, developer = self._dispatch_root(None)
        legacy = {key: value for key, value in developer.items()
                  if key != 'timeout_seconds'}

        requests, repair_developer = self._repair(legacy)

        self._assert_resumed(root_request, requests, repair_developer, default)

    def test_a_different_wall_budget_is_still_refused_before_the_gateway(self):
        _root_request, developer = self._dispatch_root(NON_DEFAULT_TIMEOUT)
        changed = dict(developer, timeout_seconds=NON_DEFAULT_TIMEOUT + 1)

        requests, repair_developer = self._repair(changed)

        self.assertEqual(requests, [])
        self.assertEqual(repair_developer['error_code'],
                         'DEVELOPER_GW_AGENT_SESSION_UNAVAILABLE')


class OtherRouteRepairTimeoutTests(unittest.TestCase):
    """The delegate arguments a repair builds, resolved by the real route resolver."""

    def _delegated(self, profile, **recorded):
        developer = dict(
            provider_profile=profile, read_paths=['src.py'], write_paths=['src.py'],
            egress_basis='Synthetic test content only.', owner_assignment_ref=None,
            **recorded)
        task = {'task_id': REPAIR_ID,
                'pm_assignment': {'acceptance': list(REPAIR_ACCEPTANCE)}}
        store = SimpleNamespace(get=lambda _task_id: {'task_id': ROOT_ID})
        captured = []
        registration = SimpleNamespace(root='/registered/d6')
        with patch.object(review_repair, '_registered_d6',
                          return_value=(registration, None)), \
                patch.object(task_submission_cli, '_scope_advice_items', return_value=[]):
            review_repair._delegate_repair(
                task=task, developer=developer, packet=_packet(),
                executor_task=EXECUTOR, store=store,
                delegate=lambda args, store: captured.append(args) or 0)
        self.assertEqual(len(captured), 1)
        return captured[0]

    def test_recorded_timeout_is_the_resolved_repair_timeout(self):
        for profile in ('claude', 'agy', 'opencode'):
            with self.subTest(profile=profile):
                args = self._delegated(profile, timeout_seconds=NON_DEFAULT_TIMEOUT)
                self.assertEqual(args.timeout, NON_DEFAULT_TIMEOUT)
                self.assertEqual(
                    task_submission_cli._delegate_timeout(args, profile),
                    NON_DEFAULT_TIMEOUT)

    def test_unrecorded_timeout_resolves_to_the_route_default(self):
        for profile in ('claude', 'agy', 'opencode'):
            with self.subTest(profile=profile):
                args = self._delegated(profile)
                self.assertIsNone(args.timeout)
                self.assertEqual(
                    task_submission_cli._delegate_timeout(args, profile),
                    task_submission_cli._delegate_timeout(Namespace(), profile))


class RepairReviewTimeoutTests(unittest.TestCase):
    """repair_review hands the ROOT Developer's timeout to the delegate."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        record = repair_fixtures._record()
        record['developer']['timeout_seconds'] = NON_DEFAULT_TIMEOUT
        self.store = repair_fixtures.TempTaskStore(temp.name, record)
        worker_policy_fixture.install(self)

    def _repair(self):
        captured = []

        def recorder(**request):
            return {'task_id': request['repair_task_id'], 'pm_assignment': {
                'acceptance': list(request['developer']['acceptance'])}}

        registration = SimpleNamespace(root='/registered/d6')
        with patch.object(review_repair.worker_dispatch, 'evaluate',
                          return_value=SimpleNamespace(allowed=True)), \
                patch.object(review_repair, '_registered_d6',
                             return_value=(registration, None)), \
                patch.object(task_submission_cli, '_scope_advice_items', return_value=[]):
            review_repair.repair_review(
                store=self.store, task_id=repair_fixtures.TASK,
                executor_task=repair_fixtures.EXECUTOR, pr_number=repair_fixtures.PR,
                github_get=lambda _path: [repair_fixtures._comment()],
                current_head=lambda _task, _executor: repair_fixtures.HEAD,
                repair_task_recorder=recorder,
                delegate_callable=lambda args, store: captured.append(args) or 0)
        self.assertEqual(len(captured), 1)
        return captured[0]

    def test_review_repair_keeps_the_root_timeout(self):
        args = self._repair()

        self.assertEqual(args.provider, 'agy')
        self.assertEqual(args.timeout, NON_DEFAULT_TIMEOUT)

    def test_a_replacement_writer_does_not_take_the_former_route_timeout(self):
        def replaced(_store, _root, developer, _executor_task):
            return dict(developer, provider_profile='opencode', owner_assignment_ref=None)

        with patch.object(direct_reassignment, 'authoring_route', side_effect=replaced):
            args = self._repair()

        self.assertEqual(args.provider, 'opencode')
        self.assertIsNone(args.timeout)


if __name__ == '__main__':
    unittest.main()
