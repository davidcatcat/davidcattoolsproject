"""#3495 B2 (home LLM child): `task retry-start` retries a failed gw-agent start.

Design: docs/design/start-failure-retry-2188.md (#3495 Slice B2, home LLM).

What runs for real: run_task_retry_start, run_task_gw_agent_delegate (first
dispatch and retry), _start_retry_claim, _gw_agent_retry_record_checks, the
start_failure predicates (gw_agent_record_checks, gw_agent_classify,
retry_checks), the dispatch gate (worker_dispatch.authorize_task_store_change
with START_RETRY, _start_retry_valid and its per-route identity rule, and
worker_dispatch.authorize_dispatch at the adapter boundary), the repo route
configuration, and the #2188 TaskStore field rules, which GateStore below
calls on every write.
What is injected: the gw-agent route runner and route object, the gateway
endpoint and role profile, the session call site, the live D6 probe (section
2 check 6), the D6 registry reads, the Owner policy decision
(worker_dispatch.evaluate, recorded so the dispatch key is checked), the
gw-agent hold and availability recording, the PM caller check, the quota read
(recorded too), the remote test policy and the chain lock (passed through).
Every refusal is the production code's own; no check is disabled.

Test data (Owner #763 A): plain English prose and SHA digests of fixed prose
only. No credential-shaped strings.
"""

import copy
import hashlib
import io
import json
import unittest
from argparse import Namespace
from contextlib import ExitStack, redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import start_failure
from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool import worker_dispatch
from llmtool.developer_routes import RouteError
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStoreConflict


def _sha1(text):
    return hashlib.sha1(text.encode('utf-8')).hexdigest()


def _sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


D6 = 'retry-start-home-llm-d6'
HEAD = _sha1('home llm retry start fixture head')
EARLIER_HEAD = _sha1('home llm retry start fixture earlier head')
CONTRACT = _sha256('home llm retry start fixture contract')
POLICY_SHA = _sha256('home llm retry start fixture policy')
PM_SESSION = 'pm-retry-start-home-llm-fixture'
ROOT = '/nonexistent/retry-start-home-llm-d6'
COMMON = '/nonexistent/retry-start-home-llm-common'
BRANCH = 'feat/retry-start-home-llm'
SESSION_REF = 'home LLM retry fixture session'
MODEL = 'fixture-home-model'
DATA_CLASS = 'SYNTHETIC'
WRITE = 'docs/home_llm_retry_note.md'
READ = sorted(['docs/home_llm_retry_context.md', WRITE])
ACCEPTANCE = ['The note states the home LLM retry outcome.']
EGRESS = 'Synthetic fixture prose only.'
PR = 3495
FAMILY = 'pr-3495'
REVIEW_TEXT = 'The retry note must say why the first start failed and what was done.'

REGISTRATION = SimpleNamespace(
    task_id=D6, trusted_agent_id='gw-agent-developer', session_ref=SESSION_REF,
    native_session_id=None, root=ROOT, common_dir=COMMON, branch=BRANCH, source_sha=HEAD)
SNAPSHOT = SimpleNamespace(head=HEAD, root=ROOT, common_dir=COMMON, branch=BRANCH)

# The fields run_task_gw_agent_delegate writes on main for a pre-spawn
# RouteError: its claim, then model_provenance at DISPATCHING. No
# owner_assignment_ref, no executor_task_id, no dispatch_boundary.
MAIN_GW_PENDING_FIELDS = frozenset((
    'assignment_id', 'selection_source', 'state', 'provider_profile',
    'provider_type', 'model', 'backend_session_semantics', 'session_id',
    'source_sha', 'source_sha_binding', 'read_paths', 'write_paths',
    'acceptance', 'context_sha256', 'egress_basis', 'input_bytes',
    'max_tokens', 'artifact_format', 'artifact', 'artifact_sha256', 'usage',
    'error_code', 'execution', 'created_at', 'timeout_seconds',
    'direct_result_callback', 'data_class', 'quota_basis',
))
MAIN_GW_FAILED_FIELDS = MAIN_GW_PENDING_FIELDS | {'model_provenance'}


class GateStore:
    """In-memory Task store that applies the real gate and #2188 rules to each write.

    Order as in TaskStore._update_record: the expected fields, the
    repair_packet write-once rule, the dispatch gate (a denial keeps its
    audit entry), the start_failures append rule, then the field validators.
    append_dispatch_audit serves worker_dispatch.authorize_dispatch.
    """

    root = '/nonexistent/retry-start-home-llm-store'

    def __init__(self):
        self.records = {}
        self.before_bind = None
        self.bound = []

    def _seal(self, record):
        body = {key: value for key, value in record.items() if key != 'record_sha256'}
        record['record_sha256'] = hashlib.sha256(json.dumps(
            body, sort_keys=True, ensure_ascii=True).encode('ascii')).hexdigest()
        self.records[record['task_id']] = record
        return copy.deepcopy(record)

    def add(self, record):
        return self._seal(copy.deepcopy(record))

    def force(self, task_id, **changes):
        """Test setup only: change a record without the gate."""
        record = copy.deepcopy(self.records[task_id])
        record.update(copy.deepcopy(changes))
        return self._seal(record)

    def task_ids(self):
        return sorted(self.records)

    def get(self, task_id):
        if task_id not in self.records:
            raise LLMToolError('task not found')
        return copy.deepcopy(self.records[task_id])

    def update(self, task_id, **changes):
        return self._commit(task_id, None, changes, None)

    def compare_and_update(self, task_id, *, expected, **changes):
        return self._commit(task_id, expected, changes, None)

    def d6_bind_compare_and_update(self, task_id, *, executor_task_id, expected,
                                   d6_unchanged=None, **changes):
        if self.before_bind is not None:
            self.before_bind(self, task_id)
        saved = self._commit(task_id, expected, changes, d6_unchanged)
        self.bound.append(copy.deepcopy(changes.get('developer')))
        return saved

    def append_dispatch_audit(self, task_id, entry, *, expected):
        current = self.get(task_id)
        if any(current.get(key) != value for key, value in expected.items()):
            raise TaskStoreConflict()
        current['dispatch_audit'] = list(current.get('dispatch_audit', [])) + [
            copy.deepcopy(entry)]
        return self._seal(current)

    def _commit(self, task_id, expected, changes, d6_unchanged):
        current = self.get(task_id)
        if expected is not None and any(current.get(key) != value
                                        for key, value in expected.items()):
            raise TaskStoreConflict()
        changes = copy.deepcopy(changes)
        task_store._check_repair_packet_write(current, changes)
        denial = worker_dispatch.authorize_task_store_change(
            current, changes, expected, d6_unchanged=d6_unchanged)
        if denial is not None:
            self._seal(current)
            raise denial
        task_store._check_start_failures_write(current, changes)
        current.update(changes)
        if 'start_failures' in current:
            task_store._validate_start_failures(current)
        if 'repair_packet' in current:
            task_store._validate_repair_packet_text(current['repair_packet'])
        return self._seal(current)


class HomeRunner:
    """Injected gw-agent route runner.

    ``launched=False``: a pre-spawn RouteError, raised before the gate as
    run_route does for the gw-agent start-failure codes. ``launched=True``:
    the run re-checks the gate (the D6 binding and the Owner policy), then
    the gateway reports a model error, which is never a start failure.
    """

    def __init__(self, error='GW_AGENT_MODEL_ERROR', *, launched=True):
        self.error = error
        self.launched = launched
        self.calls = []

    def __call__(self, route, request, *, gate, boundary, snapshot, on_launch):
        self.calls.append((route, dict(request)))
        if self.launched:
            gate()
        raise RouteError(self.error)


class FakeSite:
    """Injected gw_agent_callsite.SessionCallSite: records what it was given."""

    made = []

    def __init__(self, root, *, executor_task_id, task_id, repair_excerpt, data_class):
        self.executor_task_id = executor_task_id
        self.task_id = task_id
        self.repair_excerpt = repair_excerpt
        self.data_class = data_class
        self.is_repair = False
        self.gateway_task_id = task_id
        self.findings = []
        FakeSite.made.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def check_scope(self, task_input):
        return None

    def route_fields(self):
        return {}

    def after_result(self, session_id, task_input):
        return None


class Boundary:
    def prepare(self, root, paths, state_dirs=()):
        return ('fixture-policy', True)

    def verify(self, root, paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': _sha256('fixture boundary')}


def clean_probe(source_sha, write_paths=None):
    return source_sha == HEAD


def task_record(*, route='gw-agent', **extra):
    task_id = task_store.new_id()
    record = {
        'schema_version': 2, 'task_id': task_id, 'run_id': task_store.new_id(),
        'pm_session_id': PM_SESSION, 'state': 'PM_RESPONDED',
        'request': 'Write one short note about the home LLM retry outcome.',
        'response': '{"summary":"Write the home LLM retry note."}',
        'task_binding': {'task_id': task_id, 'contract_digest': CONTRACT},
        'pm_assignment': {'route': route, 'risk': 'LOW',
                          'goal': 'Write the home LLM retry note.',
                          'acceptance': list(ACCEPTANCE)},
        'developer': None, 'completion': None,
        'created_at': '2026-12-06T00:00:00Z', 'updated_at': '2026-12-06T00:00:00Z',
    }
    record.update(extra)
    return record


def main_completion(task):
    """The completion run_task_gw_agent_delegate builds on main for REGISTRATION."""
    return {
        'state': 'WAITING_EXECUTOR', 'executor_task_id': D6, 'reviewer_task_id': None,
        'evidence': {
            'task_id': task['task_id'], 'run_id': task['run_id'],
            'contract_digest': CONTRACT, 'executor_identity': 'gw-agent-developer',
            'executor_session_ref': SESSION_REF, 'executor_native_session_id': None,
            'executor_native_session': 'UNKNOWN', 'execution_mode': 'DIRECT_D6',
            'root': ROOT, 'common_dir': COMMON, 'branch': BRANCH,
            'source_sha': HEAD, 'result_head': None},
        'missing_gates': [], 'pm_dispatch': 'NOT_STARTED', 'pm_response': None,
        'pm_recommendation': None, 'pm_usage': None, 'pm_error_code': None,
    }


def main_callback(task):
    """The result callback main's _direct_result_callback writes for REGISTRATION."""
    return {
        'state': 'WAITING_EXECUTOR', 'executor_task_id': D6,
        'evidence': dict(main_completion(task)['evidence'], executor_task_id=D6,
                         verification_state='NOT_STARTED', test_policy='LOCAL'),
        'missing_gates': [], 'pm_dispatch': 'NOT_STARTED', 'pm_response': None,
        'pm_recommendation': None, 'pm_usage': None, 'pm_error_code': None,
    }


def main_failed_developer(task, *, code='DEVELOPER_GW_AGENT_CONFIG_INVALID'):
    """A failed gw-agent start written field by field as main writes it."""
    return {
        'assignment_id': task_store.new_id(), 'selection_source': 'PM',
        'state': 'DEVELOPER_UNAVAILABLE', 'provider_profile': 'gw-agent',
        'provider_type': 'gw-agent-cli', 'model': MODEL,
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'session_id': 'dev-' + task_store.new_id(), 'source_sha': HEAD,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED', 'read_paths': list(READ),
        'write_paths': [WRITE], 'acceptance': list(ACCEPTANCE),
        'context_sha256': _sha256('home llm fixture prompt'), 'egress_basis': EGRESS,
        'input_bytes': 2048, 'max_tokens': None, 'artifact_format': 'unified_diff',
        'artifact': None, 'artifact_sha256': None, 'usage': None, 'error_code': code,
        'execution': None, 'created_at': '2026-12-06T00:00:00Z',
        'timeout_seconds': 600, 'direct_result_callback': main_callback(task),
        'data_class': DATA_CLASS,
        'quota_basis': cli._unknown_quota_basis('gw-agent'),
        'model_provenance': {
            'requested_model': MODEL, 'resolved_model': MODEL,
            'model_source': 'UNKNOWN', 'model_family': 'UNKNOWN',
            'provider_model': None},
    }


def review_packet(root_id, *, version, comment_id):
    """(P, packet_sha256 of P) for one review repair, as review_repair builds them."""
    packet = {
        'task': root_id, 'pr': PR, 'executor_task': D6, 'failed_head': HEAD,
        'version': version, 'verdict_comment_id': comment_id, 'findings_count': 1,
        'reviewer_text_excerpt_untrusted_data': REVIEW_TEXT,
    }
    return packet, _sha256(start_failure.canonical(packet))


def repair_claim(repair_task_id, *, packet_sha256, comment_id=8101, version=1):
    return {
        'executor_task': D6, 'pr': PR, 'head_sha': HEAD, 'version': version,
        'attempt': 1, 'family': FAMILY, 'state': 'DISPATCHED',
        'repair_task_id': repair_task_id, 'comment_id': comment_id,
        'packet_sha256': packet_sha256, 'claimed_at': '2026-12-06T01:00:00Z',
    }


class HomeLlmRetryStartTests(unittest.TestCase):
    def setUp(self):
        self.d6_binding_args = []
        self.evaluated = []
        self.quota_reads = []
        self.quota_code = None
        self.hold = None
        self.policy = 'ALLOWED'
        self.test_policy = 'LOCAL'
        FakeSite.made = []

        def d6_binding(args):
            self.d6_binding_args.append(args)
            return REGISTRATION, SNAPSHOT

        def evaluate(worker_key, owner_assignment_ref=None, task_id=None):
            self.evaluated.append((worker_key, owner_assignment_ref, task_id))
            if self.policy == 'PAUSED':
                return worker_dispatch.PolicyDecision(
                    worker_key, False, 'OWNER_PAUSED', POLICY_SHA)
            return worker_dispatch.PolicyDecision(
                worker_key, True, 'OWNER_POLICY_ALLOWED', POLICY_SHA)

        def quota_refusal(read, worker_key, **gate_args):
            self.quota_reads.append((worker_key, gate_args))
            return self.quota_code

        route = SimpleNamespace(route='gw-agent',
                                validate_profile=lambda model, effort: (model, effort))
        stack = ExitStack()
        self.addCleanup(stack.close)
        for patcher in (
                patch('llmtool.gw_agent_sessions.sweep_quietly'),
                patch.object(cli.worker_availability, 'gw_agent_refusal',
                             side_effect=lambda store: self.hold),
                patch.object(cli.worker_availability, 'record_gw_agent_failure'),
                patch.object(cli, '_delegate_d6_binding', side_effect=d6_binding),
                patch.object(cli.task_completion, 'validate_task_binding', return_value=None),
                patch.object(cli.task_completion, 'bind_executor_task',
                             return_value=(REGISTRATION, SNAPSHOT)),
                patch.object(cli, '_delegate_timeout', return_value=600),
                patch.object(cli, '_gw_agent_endpoint', return_value=(
                    {'type': 'openai-compatible', 'model': MODEL,
                     'base_url': 'https://gateway.example.invalid'},
                    {'max_tokens': 4096})),
                patch.object(cli, 'installed_gateway_stale', return_value=False),
                patch.object(cli, '_gw_agent_developer_profile',
                             return_value=(MODEL, 'low')),
                patch.object(cli, '_remote_receipt_test_policy',
                             side_effect=lambda task, read_paths=(): self.test_policy),
                patch.object(cli, 'GwAgentRoute', return_value=route),
                patch.object(cli, 'for_platform', return_value=Boundary()),
                patch.object(cli, 'cleanup_audit_copies'),
                patch.object(cli.gw_agent_callsite, 'SessionCallSite', FakeSite),
                patch.object(cli, 'run_task_direct_result_event', return_value=0),
                patch.object(cli, '_task_view',
                             side_effect=lambda record: {'task_id': record['task_id']}),
                # The chain locks and the chain-wide count are covered by
                # test_task_delegate_repair_cap; the claim runs through here.
                patch.object(cli, '_delegate_chain_gate',
                             side_effect=lambda args, store, d6_binding, claim: claim()),
                patch.object(cli, '_check_delegate_repair_cap', return_value=None),
                patch.object(cli.worker_availability, 'quota_refusal',
                             side_effect=quota_refusal),
                patch.object(worker_dispatch, 'evaluate', side_effect=evaluate),
                patch('llmtool.pm_caller.check_caller', return_value=None),
                redirect_stdout(io.StringIO())):
            stack.enter_context(patcher)
        self.store = GateStore()

    # -- helpers ---------------------------------------------------------

    def gw_args(self, task_id, *, packet=None):
        return Namespace(
            task_id=task_id, provider='gw-agent', mode='direct', selection_source='PM',
            executor_task=D6, read_path=list(READ), write_path=[WRITE],
            acceptance=list(ACCEPTANCE), egress_basis=EGRESS, data_class=DATA_CLASS,
            repair_packet=packet, context_stdin=False, timeout=None)

    def first_delegate(self, task_id, *, packet=None,
                       code='GW_AGENT_CONFIG_INVALID', launched=False):
        """Run the real gw-agent delegate once with a route that fails."""
        runner = HomeRunner(code, launched=launched)
        self.assertEqual(cli.run_task_gw_agent_delegate(
            self.gw_args(task_id, packet=packet), store=self.store,
            route_runner=runner), 1)
        record = self.store.get(task_id)
        self.assertEqual(record['developer']['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(record['developer']['error_code'], 'DEVELOPER_' + code)
        return record

    def started_task(self, **extra):
        task = self.store.add(task_record(**extra))
        return self.first_delegate(task['task_id'])

    def retry(self, task_id, *, runner=None, probe=clean_probe, executor_task=D6):
        runner = HomeRunner() if runner is None else runner
        status = cli.run_task_retry_start(
            Namespace(task_id=task_id, executor_task=executor_task, pm_session=PM_SESSION),
            store=self.store, route_runner=runner, d6_unchanged=probe)
        return status, runner

    def assert_refused(self, task_id, code, *, probe=clean_probe, executor_task=D6,
                       error=LLMToolError):
        before = self.store.get(task_id)
        runner = HomeRunner()
        with patch.object(cli, 'run_task_agy_delegate') as agy, \
                patch.object(cli, 'run_task_claude_delegate') as claude, \
                self.assertRaises(error) as raised:
            self.retry(task_id, runner=runner, probe=probe, executor_task=executor_task)
        self.assertTrue(str(raised.exception).startswith(code), str(raised.exception))
        self.assertEqual(runner.calls, [])
        agy.assert_not_called()
        claude.assert_not_called()
        self.assertEqual(self.store.get(task_id), before)
        return raised.exception

    def assert_retried(self, record, failed, completion):
        developer = record['developer']
        # The retried run launched and its post-spawn failure was recorded.
        self.assertEqual(developer['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(developer['error_code'], 'DEVELOPER_GW_AGENT_MODEL_ERROR')
        # The route never changes.
        self.assertEqual(developer['provider_profile'], 'gw-agent')
        self.assertEqual(developer['provider_type'], 'gw-agent-cli')
        self.assertNotEqual(developer['assignment_id'], failed['assignment_id'])
        self.assertNotEqual(developer['session_id'], failed['session_id'])
        for field in ('source_sha', 'read_paths', 'write_paths', 'acceptance',
                      'egress_basis', 'selection_source', 'data_class',
                      'direct_result_callback'):
            self.assertEqual(developer[field], failed[field], field)
        self.assertNotIn('executor_task_id', developer)
        self.assertNotIn('owner_assignment_ref', developer)
        self.assertEqual(record['completion'], completion)
        entry = record['start_failures'][-1]
        self.assertEqual(entry['failed_developer'], failed)
        self.assertEqual(entry['retry_assignment_id'], developer['assignment_id'])
        self.assertEqual(entry['d6_head'], HEAD)
        self.assertEqual(entry['pm_session_id'], PM_SESSION)
        audit = record['dispatch_audit']
        start = [item for item in audit if item['action'] == 'START_RETRY']
        self.assertEqual((start[-1]['worker_key'], start[-1]['decision']),
                         ('gw-agent', 'ALLOWED'))
        self.assertEqual(start[-1]['assignment_id'], developer['assignment_id'])
        dispatch = [item for item in audit if item['action'] == 'DISPATCH' and
                    item.get('assignment_id') == developer['assignment_id']]
        self.assertTrue(dispatch)
        self.assertTrue(all((item['worker_key'], item['decision']) == ('gw-agent', 'ALLOWED')
                            for item in dispatch), dispatch)
        # The retry rebinds the D6 recorded at the failed start.
        self.assertEqual(self.d6_binding_args[-1].cwd, ROOT)
        self.assertEqual(self.d6_binding_args[-1].executor_task, D6)
        self.assertEqual(self.d6_binding_args[-1].data_class, DATA_CLASS)

    # -- the command drives the gw-agent delegate ----------------------------

    def test_failed_home_llm_start_is_retried_through_the_gw_agent_delegate(self):
        record = self.started_task()
        failed, completion = record['developer'], record['completion']
        with patch.object(cli, 'run_task_claude_delegate') as claude, \
                patch.object(cli, 'run_task_agy_delegate') as agy:
            status, runner = self.retry(record['task_id'])
        claude.assert_not_called()
        agy.assert_not_called()
        self.assertEqual(status, 1)
        self.assertEqual(len(runner.calls), 1)
        route, request = runner.calls[0]
        self.assertEqual(route.route, 'gw-agent')
        self.assertEqual(request['expected_head'], HEAD)
        self.assertEqual(request['write_paths'], [WRITE])
        self.assertEqual(request['task']['data_class'], 'synthetic')
        self.assertIsNone(FakeSite.made[-1].repair_excerpt)
        after = self.store.get(record['task_id'])
        self.assert_retried(after, failed, completion)
        self.assertEqual(len(after['start_failures']), 1)
        self.assertEqual(after['start_failures'][0]['record_sha256'], record['record_sha256'])
        self.assertNotIn('repair_packet', after)
        # The PENDING claim the retry wrote replaced exactly the failed developer.
        pending = self.store.bound[-1]
        self.assertEqual(pending['state'], 'DEVELOPER_PENDING')
        self.assertEqual(pending['assignment_id'], after['developer']['assignment_id'])

    def test_retry_uses_the_gw_agent_dispatch_key_and_quota_gate(self):
        record = self.started_task()
        self.evaluated.clear()
        self.quota_reads.clear()
        status, _runner = self.retry(record['task_id'])
        self.assertEqual(status, 1)
        task_id = record['task_id']
        # The gw-agent key is the llmtool Task, never the D6, never another route.
        self.assertTrue(self.evaluated)
        self.assertTrue(all(call == ('gw-agent', None, task_id) for call in self.evaluated),
                        self.evaluated)
        self.assertEqual(self.quota_reads,
                         [('gw-agent', {'owner_assignment_ref': None,
                                        'policy_task_id': task_id})])

    def test_paused_gw_agent_policy_refuses_before_any_write(self):
        record = self.started_task()
        self.policy = 'PAUSED'
        error = self.assert_refused(record['task_id'], 'worker dispatch denied',
                                    error=worker_dispatch.WorkerDispatchDenied)
        self.assertEqual(error.dispatch_code, 'OWNER_PAUSED')
        self.assertEqual(self.evaluated[-1], ('gw-agent', None, record['task_id']))

    def test_gw_agent_quota_fail_refuses_before_any_write(self):
        record = self.started_task()
        self.quota_code = 'WORKER_QUOTA_FAIL'
        error = self.assert_refused(record['task_id'], 'WORKER_QUOTA_FAIL')
        self.assertIn('for gw-agent is FAIL', str(error))

    def test_gw_agent_hold_refuses_before_the_quota_read(self):
        record = self.started_task()
        self.quota_reads.clear()
        self.hold = 'GW_AGENT_FIXTURE_HOLD'
        error = self.assert_refused(record['task_id'], 'GW_AGENT_FIXTURE_HOLD')
        self.assertIn('gw-agent dispatch is held', str(error))
        self.assertEqual(self.quota_reads, [])

    # -- the record main writes, admitted by the real gate -------------------

    def test_first_claim_has_exactly_the_main_fields(self):
        record = self.started_task()
        self.assertEqual(set(self.store.bound[0]), MAIN_GW_PENDING_FIELDS)
        self.assertEqual(set(record['developer']), MAIN_GW_FAILED_FIELDS)
        self.assertNotIn('owner_assignment_ref', record['developer'])
        self.assertNotIn('executor_task_id', record['developer'])
        self.assertTrue(start_failure.gw_agent_record_checks(record).start_failure)

    def test_retry_writes_the_fields_of_a_first_dispatch(self):
        record = self.started_task()
        first_pending = self.store.bound[-1]
        status, _runner = self.retry(record['task_id'])
        self.assertEqual(status, 1)
        retry_pending = self.store.bound[-1]
        self.assertEqual(retry_pending['state'], 'DEVELOPER_PENDING')
        self.assertEqual(set(retry_pending), set(first_pending))
        self.assertEqual(set(retry_pending), MAIN_GW_PENDING_FIELDS)

    def test_failed_start_recorded_before_this_change_is_retried(self):
        # Built field by field with exactly the fields main writes, not by the
        # delegate of this change; the real dispatch gate admits its retry.
        task = task_record()
        task['developer'] = main_failed_developer(task)
        task['completion'] = main_completion(task)
        record = self.store.add(task)
        self.assertEqual(set(record['developer']), MAIN_GW_FAILED_FIELDS)
        self.assertEqual(worker_dispatch.task_store_attempts(record, {
            'developer': dict(record['developer'], state='DEVELOPER_PENDING'),
            'start_failures': []}), [('gw-agent', 'START_RETRY')])
        status, _runner = self.retry(record['task_id'])
        self.assertEqual(status, 1)
        self.assert_retried(self.store.get(record['task_id']), record['developer'],
                            record['completion'])

    def test_executor_task_comes_from_the_stored_completion(self):
        record = self.started_task()
        self.assertEqual(cli._start_retry_executor(record), D6)
        other = dict(record, developer=dict(record['developer'], executor_task_id='other-d6'))
        self.assertIsNone(cli._start_retry_executor(other))
        self.assert_refused(record['task_id'], 'START_RETRY_D6_CHANGED',
                            executor_task='another-d6')

    # -- the rebuilt result callback must be the failed start's ---------------

    def test_changed_test_policy_refuses_before_any_write(self):
        record = self.started_task()
        self.test_policy = 'REMOTE_RECEIPT'
        error = self.assert_refused(record['task_id'], 'START_RETRY_CONFLICT')
        self.assertIn('result callback', str(error))

    def test_changed_callback_binding_field_refuses_before_any_write(self):
        record = self.started_task()
        failed = record['developer']
        callback = copy.deepcopy(failed['direct_result_callback'])
        callback['evidence']['branch'] = 'feat/another-branch'
        self.store.force(record['task_id'],
                         developer=dict(failed, direct_result_callback=callback))
        error = self.assert_refused(record['task_id'], 'START_RETRY_CONFLICT')
        self.assertIn('result callback', str(error))

    def test_changed_callback_executor_task_refuses_before_any_write(self):
        record = self.started_task()
        failed = record['developer']
        callback = dict(failed['direct_result_callback'], executor_task_id='other-d6')
        self.store.force(record['task_id'],
                         developer=dict(failed, direct_result_callback=callback))
        error = self.assert_refused(record['task_id'], 'START_RETRY_CONFLICT')
        self.assertIn('result callback', str(error))

    # -- refusals under the chain locks ----------------------------------

    def test_dirty_d6_refuses_check_6_under_the_chain_lock(self):
        record = self.started_task()
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE',
                                    probe=lambda source_sha, write_paths=None: False)
        self.assertIn('check 6', str(error))

    def test_post_spawn_gw_agent_code_refuses_check_2(self):
        task = self.store.add(task_record())
        self.first_delegate(task['task_id'], code='GW_AGENT_MODEL_ERROR', launched=True)
        error = self.assert_refused(task['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 2', str(error))

    def test_developer_changed_under_the_chain_lock_refuses_conflict(self):
        record = self.started_task()
        replaced = dict(record['developer'], error_code='DEVELOPER_GW_AGENT_PROFILE_INVALID')

        def gate(args, store, d6_binding, claim):
            store.force(args.task_id, developer=replaced)
            return claim()

        runner = HomeRunner()
        with patch.object(cli, '_delegate_chain_gate', side_effect=gate), \
                self.assertRaises(LLMToolError) as raised:
            self.retry(record['task_id'], runner=runner)
        self.assertTrue(str(raised.exception).startswith('START_RETRY_CONFLICT'))
        self.assertEqual(runner.calls, [])
        after = self.store.get(record['task_id'])
        self.assertEqual(after['developer'], replaced)
        self.assertNotIn('start_failures', after)

    def test_concurrent_write_before_the_cas_refuses_conflict(self):
        record = self.started_task()

        def concurrent(store, task_id):
            store.force(task_id, updated_at='2026-12-06T09:00:00Z')

        self.store.before_bind = concurrent
        runner = HomeRunner()
        with self.assertRaises(LLMToolError) as raised:
            self.retry(record['task_id'], runner=runner)
        self.assertTrue(str(raised.exception).startswith('START_RETRY_CONFLICT'))
        self.assertEqual(runner.calls, [])
        after = self.store.get(record['task_id'])
        self.assertEqual(after['developer'], record['developer'])
        self.assertNotIn('start_failures', after)

    def test_delegate_refuses_a_developer_it_was_not_given(self):
        record = self.started_task()
        other = dict(record['developer'], assignment_id=task_store.new_id())
        runner = HomeRunner()
        with self.assertRaises(LLMToolError) as raised:
            cli.run_task_gw_agent_delegate(
                self.gw_args(record['task_id']), store=self.store, route_runner=runner,
                expected_failed_developer=other, d6_unchanged=clean_probe)
        self.assertTrue(str(raised.exception).startswith('START_RETRY_CONFLICT'))
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.store.get(record['task_id']), record)

    def test_first_dispatch_still_refuses_an_existing_developer(self):
        record = self.started_task()
        runner = HomeRunner()
        with self.assertRaises(LLMToolError) as raised:
            cli.run_task_gw_agent_delegate(
                self.gw_args(record['task_id']), store=self.store, route_runner=runner)
        self.assertIn('duplicate dispatch refused', str(raised.exception))
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.store.get(record['task_id']), record)

    def test_route_change_in_the_pm_assignment_refuses(self):
        record = self.started_task()
        assignment = dict(record['pm_assignment'], route='agy')
        self.store.force(record['task_id'], pm_assignment=assignment)
        self.assert_refused(record['task_id'], 'no matching low-risk gw-agent')

    def test_claude_reserved_d6_is_refused_as_on_a_first_dispatch(self):
        record = self.started_task()
        reserved = SimpleNamespace(**dict(vars(REGISTRATION),
                                          trusted_agent_id='claude-developer'))
        with patch.object(cli, '_delegate_d6_binding', return_value=(reserved, SNAPSHOT)):
            self.assert_refused(record['task_id'], 'D6_CLAUDE_RESERVED')

    def test_third_start_failure_goes_to_the_pm(self):
        record = self.started_task()
        for number in (1, 2):
            status, runner = self.retry(
                record['task_id'],
                runner=HomeRunner('GW_AGENT_PROFILE_INVALID', launched=False))
            self.assertEqual(status, 1)
            self.assertEqual(len(runner.calls), 1)
            after = self.store.get(record['task_id'])
            self.assertEqual(len(after['start_failures']), number)
            self.assertEqual(after['developer']['error_code'],
                             'DEVELOPER_GW_AGENT_PROFILE_INVALID')
            self.assertEqual(after['developer']['provider_profile'], 'gw-agent')
        self.assert_refused(record['task_id'], 'START_RETRY_LIMIT_REACHED')
        audit = self.store.get(record['task_id'])['dispatch_audit']
        self.assertEqual(sum(1 for item in audit if item['action'] == 'START_RETRY' and
                             item['decision'] == 'ALLOWED'), 2)

    # -- check 1: only a record the gw-agent delegate writes -----------------

    def test_gw_agent_record_with_a_foreign_field_is_refused_at_check_1(self):
        for field, value in (('dispatch_boundary', 'PREPARED'),
                             ('owner_assignment_ref', None),
                             ('executor_task_id', D6)):
            with self.subTest(field=field):
                task = task_record()
                task['developer'] = dict(main_failed_developer(task), **{field: value})
                task['completion'] = main_completion(task)
                record = self.store.add(task)
                # A gw-agent start failure by the Slice A definition, but not a
                # record the gw-agent delegate writes.
                self.assertTrue(start_failure.gw_agent_record_checks(record).start_failure)
                self.quota_reads.clear()
                error = self.assert_refused(record['task_id'],
                                            'START_RETRY_NOT_START_FAILURE')
                self.assertIn('check 1', str(error))
                self.assertEqual(self.quota_reads, [])

    def test_gw_agent_record_without_a_data_class_is_refused_at_check_1(self):
        task = task_record()
        failed = main_failed_developer(task)
        del failed['data_class']
        task.update(developer=failed, completion=main_completion(task))
        record = self.store.add(task)
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 1', str(error))

    # -- a repair Task re-sends its persisted bound packet ----------------

    def repair_fixture(self):
        root_id = task_store.new_id()
        packet, packet_sha256 = review_packet(root_id, version=1, comment_id=8101)
        task = self.store.add(task_record())
        record = self.first_delegate(task['task_id'], packet=packet)
        # The first claim persists the bound packet, as on Claude and AGY.
        self.assertEqual(record['repair_packet'], start_failure.canonical(packet))
        self.assertEqual(FakeSite.made[-1].repair_excerpt, REVIEW_TEXT)
        root = task_record(
            developer={'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'gw-agent',
                       'source_sha': EARLIER_HEAD},
            completion={'state': 'WAITING_EXECUTOR', 'executor_task_id': D6,
                        'evidence': {'source_sha': EARLIER_HEAD, 'result_head': None}},
            review_repair_claims=[repair_claim(record['task_id'],
                                               packet_sha256=packet_sha256)])
        root['task_id'] = root_id
        root['task_binding'] = dict(root['task_binding'], task_id=root_id)
        self.store.add(root)
        return record, root_id

    def test_repair_task_retry_resends_the_persisted_bound_packet(self):
        record, root_id = self.repair_fixture()
        root_before = self.store.get(root_id)
        FakeSite.made = []
        status, runner = self.retry(record['task_id'])
        self.assertEqual(status, 1)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual([site.repair_excerpt for site in FakeSite.made], [REVIEW_TEXT])
        after = self.store.get(record['task_id'])
        self.assert_retried(after, record['developer'], record['completion'])
        self.assertEqual(after['repair_packet'], record['repair_packet'])
        # No repair claim is added or changed.
        self.assertEqual(self.store.get(root_id), root_before)

    def test_repair_packet_bound_to_another_digest_refuses(self):
        record, root_id = self.repair_fixture()
        root = self.store.get(root_id)
        claims = [dict(root['review_repair_claims'][0],
                       packet_sha256=_sha256('another packet'))]
        self.store.force(root_id, review_repair_claims=claims)
        self.assert_refused(record['task_id'], 'START_RETRY_REPAIR_PACKET_MISMATCH')

    def test_delegate_refuses_a_packet_other_than_the_persisted_one(self):
        record, root_id = self.repair_fixture()
        other, _digest = review_packet(root_id, version=1, comment_id=8102)
        runner = HomeRunner()
        with self.assertRaises(LLMToolError) as raised:
            cli.run_task_gw_agent_delegate(
                self.gw_args(record['task_id'], packet=other), store=self.store,
                route_runner=runner, expected_failed_developer=record['developer'],
                d6_unchanged=clean_probe)
        self.assertTrue(str(raised.exception).startswith(
            'START_RETRY_REPAIR_PACKET_MISMATCH'))
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.store.get(record['task_id']), record)

    # -- the repair count --------------------------------------------------

    def test_pre_spawn_home_llm_failure_is_not_counted_as_a_repair(self):
        record = self.started_task()
        self.assertTrue(cli._recorded_start_failure(record))
        task = self.store.add(task_record())
        launched = self.first_delegate(task['task_id'], code='GW_AGENT_MODEL_ERROR',
                                       launched=True)
        self.assertFalse(cli._recorded_start_failure(launched))

    # -- other routes are unchanged -----------------------------------------

    def test_failed_opencode_start_is_refused_as_on_main(self):
        task = task_record(route='opencode')
        failed = main_failed_developer(task, code='OPENCODE_CONFIG_INVALID')
        failed.update(provider_profile='opencode', provider_type='opencode-cli')
        del failed['data_class']
        task.update(developer=failed, completion=main_completion(task))
        record = self.store.add(task)
        with patch.object(cli, 'run_task_gw_agent_delegate') as gw_agent:
            error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE')
        gw_agent.assert_not_called()
        self.assertIn('check 1', str(error))
        self.assertEqual(self.quota_reads, [])


if __name__ == '__main__':
    unittest.main()
