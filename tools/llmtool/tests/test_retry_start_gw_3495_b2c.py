"""#3495 B2 (home LLM child): `task retry-start` retries a failed gw-agent start.

Design: docs/design/start-failure-retry-2188.md (#3495 Slice B2, home LLM).

What runs for real: run_task_retry_start, run_task_gw_agent_delegate (first
dispatch and retry), _start_retry_claim, _gw_agent_retry_checks, the
start_failure predicates (gw_agent_record_checks, gw_agent_classify,
retry_checks), the dispatch gate (worker_dispatch.authorize_task_store_change
with START_RETRY, _start_retry_valid and its per-route identity rule, and
worker_dispatch.authorize_dispatch at the adapter boundary) and the #2188
TaskStore field rules, which GateStore below calls on every write.
What is injected: the gw-agent route runner and route object, the gateway
endpoint and route config, the gw-agent session call site, the live D6 probe
(section 2 check 6), the D6 registry and Git reads, the Owner policy decision
(worker_dispatch.evaluate, recorded so the dispatch key is checked), the PM
caller check, the gw-agent hold and quota reads (recorded too), the failure
filing and the chain lock (passed through). Every refusal is the production
code's own; no check is disabled.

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


D6 = 'retry-start-gw-d6'
HEAD = _sha1('home llm retry start fixture head')
EARLIER_HEAD = _sha1('home llm retry start fixture earlier head')
CONTRACT = _sha256('home llm retry start fixture contract')
POLICY_SHA = _sha256('home llm retry start fixture policy')
PM_SESSION = 'pm-retry-start-gw-fixture'
ROOT = '/nonexistent/retry-start-gw-d6'
COMMON = '/nonexistent/retry-start-gw-common'
BRANCH = 'feat/retry-start-gw'
SESSION_REF = 'Home LLM retry fixture session'
MODEL = 'fixture-home-model'
WRITE = 'docs/gw_retry_note.md'
READ = ['docs/gw_retry_context.md', WRITE]
ACCEPTANCE = ['The note states the home LLM retry outcome.']
EGRESS = 'Synthetic fixture prose only.'
DATA_CLASS = 'SYNTHETIC'
DIFF = ('diff --git a/docs/gw_retry_note.md b/docs/gw_retry_note.md\n'
        '--- a/docs/gw_retry_note.md\n+++ b/docs/gw_retry_note.md\n'
        '@@ -1 +1 @@\n-Old note.\n+New note.\n')
PR = 3495
FAMILY = 'pr-3495'
REVIEW_TEXT = 'The retry note must say why the first home LLM start failed.'

REGISTRATION = SimpleNamespace(
    task_id=D6, trusted_agent_id='gw-agent', session_ref=SESSION_REF,
    native_session_id=None, root=ROOT, common_dir=COMMON, branch=BRANCH, source_sha=HEAD)
SNAPSHOT = SimpleNamespace(head=HEAD, root=ROOT, common_dir=COMMON, branch=BRANCH)

ROUTE_CONFIG = {'routes': {'gw-agent': {
    'profile': {'context_cap_tokens': 32768, 'max_output_tokens': 4096},
    'allowed_data_classes': ['synthetic'],
    'budgets': {'max_turns': 40, 'max_input_tokens': 1000000,
                'max_output_tokens': 100000, 'max_wall_seconds': 3600,
                'max_tool_result_bytes': 65536, 'max_sent_bytes': 10485760},
    'package_path': '/nonexistent/gateway-package',
}}}
ENDPOINT = ({'type': 'openai-compatible', 'model': MODEL,
             'base_url': 'https://gateway.invalid'}, {'max_tokens': 4096})

# The developer run_task_gw_agent_delegate claims on main (DEVELOPER_PENDING):
# no owner_assignment_ref and no executor_task_id.
MAIN_GW_PENDING_FIELDS = frozenset((
    'assignment_id', 'selection_source', 'state', 'provider_profile',
    'provider_type', 'model', 'backend_session_semantics', 'session_id',
    'source_sha', 'source_sha_binding', 'read_paths', 'write_paths',
    'acceptance', 'context_sha256', 'egress_basis', 'input_bytes',
    'max_tokens', 'artifact_format', 'artifact', 'artifact_sha256', 'usage',
    'error_code', 'execution', 'created_at', 'timeout_seconds',
    'direct_result_callback', 'data_class', 'quota_basis',
))
# ... and its pre-spawn failure record adds model_provenance (DISPATCHING).
MAIN_GW_FAILED_FIELDS = MAIN_GW_PENDING_FIELDS | {'model_provenance'}


class GateStore:
    """In-memory Task store that applies the real gate and #2188 rules to each write.

    Order as in TaskStore._update_record: the expected fields, the
    repair_packet write-once rule, the dispatch gate (a denial keeps its
    audit entry), the start_failures append rule, then the field validators.
    append_dispatch_audit appends one adapter entry under its preconditions,
    as TaskStore.append_dispatch_audit does.
    """

    root = '/nonexistent/retry-start-gw-store'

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

    def append_dispatch_audit(self, task_id, entry, *, expected=None):
        current = self.get(task_id)
        if any(current.get(key) != value for key, value in (expected or {}).items()):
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


class GwRunner:
    """Injected gw-agent route runner: a pre-spawn RouteError, or a run that launches.

    A pre-spawn failure raises before the gate and on_launch, as run_route does
    for the gw-agent start-failure codes. A run re-checks the gate, crosses
    the launch boundary and returns a result.
    """

    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def __call__(self, route, request, *, gate, boundary, snapshot, on_launch):
        self.calls.append((route, dict(request)))
        if self.error is not None:
            raise RouteError(self.error)
        if not gate():
            raise RouteError('GW_AGENT_DISPATCH_DENIED')
        on_launch()
        return SimpleNamespace(
            model=MODEL, session_id=None, exit_code=0,
            stdout_sha256=_sha256('home llm retry run output'), elapsed_ms=900,
            cleanup_status='CONFIRMED', usage=None, provider_evidence=None,
            summary='Updated the retry note.', stderr_excerpt=None)

    @property
    def requests(self):
        return [request for _route, request in self.calls]


class FakeGwRoute:
    def __init__(self, config):
        self.route = 'gw-agent'
        self.config = config
        self.audit_copy_path = '/nonexistent/gw-retry-audit.jsonl'
        self._result = {'audit_sha256': _sha256('home llm retry audit')}

    def validate_profile(self, model, effort):
        return None


class FakeSite:
    """The gw-agent session call site, recording the repair excerpt it was given."""

    opened = []

    def __init__(self, root, *, executor_task_id, task_id, repair_excerpt, data_class):
        self.executor_task_id = executor_task_id
        self.task_id = task_id
        self.repair_excerpt = repair_excerpt
        self.data_class = data_class
        self.is_repair = False
        FakeSite.opened.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def route_fields(self):
        return {}

    def after_result(self, session_id, task_input):
        return None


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
            'contract_digest': CONTRACT, 'executor_identity': 'gw-agent',
            'executor_session_ref': SESSION_REF, 'executor_native_session_id': None,
            'executor_native_session': 'UNKNOWN', 'execution_mode': 'DIRECT_D6',
            'root': ROOT, 'common_dir': COMMON, 'branch': BRANCH,
            'source_sha': HEAD, 'result_head': None},
        'missing_gates': [], 'pm_dispatch': 'NOT_STARTED', 'pm_response': None,
        'pm_recommendation': None, 'pm_usage': None, 'pm_error_code': None,
    }


def main_failed_developer(task, *, code='DEVELOPER_GW_AGENT_CONFIG_INVALID'):
    """A failed gw-agent start written field by field as main writes it (no new field)."""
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
        'timeout_seconds': 600,
        'direct_result_callback': {
            'state': 'WAITING_EXECUTOR', 'executor_task_id': D6,
            'evidence': dict(main_completion(task)['evidence'], executor_task_id=D6,
                             verification_state='NOT_STARTED', test_policy='LOCAL'),
            'missing_gates': [], 'pm_dispatch': 'NOT_STARTED', 'pm_response': None,
            'pm_recommendation': None, 'pm_usage': None, 'pm_error_code': None},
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


def repair_claim(repair_task_id, *, packet_sha256, comment_id=8001, version=1):
    return {
        'executor_task': D6, 'pr': PR, 'head_sha': HEAD, 'version': version,
        'attempt': 1, 'family': FAMILY, 'state': 'DISPATCHED',
        'repair_task_id': repair_task_id, 'comment_id': comment_id,
        'packet_sha256': packet_sha256, 'claimed_at': '2026-12-06T01:00:00Z',
    }


class GwAgentRetryStartTests(unittest.TestCase):
    def setUp(self):
        self.d6_binding_args = []
        self.evaluated = []
        self.quota_reads = []
        self.quota_code = None
        self.hold = None
        self.policy = 'ALLOWED'
        self.test_policy = 'LOCAL'
        self.filed_failures = []
        FakeSite.opened = []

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

        def record_failure(store, **facts):
            self.filed_failures.append(facts.get('error_code'))

        stack = ExitStack()
        self.addCleanup(stack.close)
        for patcher in (
                patch.object(cli, '_delegate_d6_binding', side_effect=d6_binding),
                patch.object(cli.task_completion, 'validate_task_binding', return_value=None),
                patch.object(cli.task_completion, 'bind_executor_task',
                             return_value=(REGISTRATION, SNAPSHOT)),
                patch.object(cli.task_completion, 'read_d6_registration',
                             return_value=REGISTRATION),
                patch.object(cli.task_completion, 'collect_git_snapshot', return_value=SNAPSHOT),
                patch.object(cli.task_completion, '_worktree_diff',
                             return_value=([WRITE], DIFF.encode('utf-8'))),
                patch.object(cli, '_delegate_timeout', return_value=600),
                patch.object(cli, 'load_route_config',
                             side_effect=lambda: copy.deepcopy(ROUTE_CONFIG)),
                patch.object(cli, '_gw_agent_endpoint',
                             side_effect=lambda: copy.deepcopy(ENDPOINT)),
                patch.object(cli.repair_policy, 'gw_agent_max_turns', return_value=8),
                patch.object(cli, 'installed_gateway_stale', return_value=False),
                patch.object(cli, '_gw_agent_developer_profile', return_value=(MODEL, 'low')),
                patch.object(cli, '_remote_receipt_test_policy',
                             side_effect=lambda *a, **k: self.test_policy),
                patch.object(cli, 'GwAgentRoute', FakeGwRoute),
                patch.object(cli.gw_agent_callsite, 'SessionCallSite', FakeSite),
                patch.object(cli, 'for_platform', return_value=None),
                patch.object(cli, 'cleanup_audit_copies', return_value=None),
                patch.object(cli, '_record_gw_agent_skill_not_delivered', return_value=None),
                patch.object(cli, '_bind_direct_native_session', return_value=False),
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
                patch.object(cli.worker_availability, 'gw_agent_refusal',
                             side_effect=lambda store: self.hold),
                patch.object(cli.worker_availability, 'record_gw_agent_failure',
                             side_effect=record_failure),
                patch('llmtool.gw_agent_sessions.sweep_quietly', return_value=None),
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
            repair_packet=packet, context_stdin=False, timeout=None, cwd=ROOT)

    def first_delegate(self, task_id, *, packet=None,
                       code='GW_AGENT_CONFIG_INVALID'):
        """Run the real gw-agent delegate once with a route that fails before any process."""
        runner = GwRunner(error=code)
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
        runner = GwRunner() if runner is None else runner
        status = cli.run_task_retry_start(
            Namespace(task_id=task_id, executor_task=executor_task, pm_session=PM_SESSION),
            store=self.store, route_runner=runner, d6_unchanged=probe)
        return status, runner

    def assert_refused(self, task_id, code, *, probe=clean_probe, executor_task=D6,
                       error=LLMToolError):
        before = self.store.get(task_id)
        runner = GwRunner()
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
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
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
        # The adapter boundary found the retry's own DISPATCH transition.
        self.assertTrue(any('authorization_id' in item for item in dispatch), dispatch)
        # The retry rebinds the D6 recorded at the failed start.
        self.assertEqual(self.d6_binding_args[-1].cwd, ROOT)
        self.assertEqual(self.d6_binding_args[-1].executor_task, D6)

    # -- the command drives the gw-agent delegate --------------------------

    def test_failed_home_llm_start_is_retried_through_the_gw_agent_delegate(self):
        record = self.started_task()
        failed, completion = record['developer'], record['completion']
        with patch.object(cli, 'run_task_claude_delegate') as claude, \
                patch.object(cli, 'run_task_agy_delegate') as agy:
            status, runner = self.retry(record['task_id'])
        claude.assert_not_called()
        agy.assert_not_called()
        self.assertEqual(status, 0)
        self.assertEqual(len(runner.calls), 1)
        route, request = runner.calls[0]
        self.assertEqual(route.route, 'gw-agent')
        self.assertEqual(request['expected_head'], HEAD)
        self.assertEqual(request['write_paths'], [WRITE])
        self.assertEqual(request['task']['data_class'], 'synthetic')
        self.assertIsNone(FakeSite.opened[-1].repair_excerpt)
        after = self.store.get(record['task_id'])
        self.assert_retried(after, failed, completion)
        self.assertEqual(len(after['start_failures']), 1)
        self.assertEqual(after['start_failures'][0]['record_sha256'], record['record_sha256'])
        self.assertNotIn('repair_packet', after)

    def test_retry_uses_the_gw_agent_dispatch_key_and_quota_gate(self):
        record = self.started_task()
        self.evaluated.clear()
        self.quota_reads.clear()
        status, _runner = self.retry(record['task_id'])
        self.assertEqual(status, 0)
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

    def test_gw_agent_hold_refuses_before_policy_and_quota(self):
        record = self.started_task()
        self.evaluated.clear()
        self.hold = 'GW_AGENT_SECURITY_HOLD'
        error = self.assert_refused(record['task_id'], 'GW_AGENT_SECURITY_HOLD')
        self.assertIn('gw-agent dispatch is held', str(error))
        self.assertEqual(self.quota_reads, [])
        self.assertEqual(self.evaluated, [])

    # -- the failed record main writes is admitted by the real gate -------

    def test_first_claim_writes_exactly_the_main_developer_fields(self):
        record = self.started_task()
        first_pending = self.store.bound[-1]
        self.assertEqual(first_pending['state'], 'DEVELOPER_PENDING')
        self.assertEqual(set(first_pending), MAIN_GW_PENDING_FIELDS)
        self.assertNotIn('owner_assignment_ref', first_pending)
        self.assertNotIn('executor_task_id', first_pending)
        self.assertEqual(set(record['developer']), MAIN_GW_FAILED_FIELDS)
        self.assertTrue(start_failure.gw_agent_record_checks(record).start_failure)

    def test_first_dispatch_and_retry_write_the_same_developer_fields(self):
        # A first dispatch that launches, on another Task, for the reference.
        first = self.store.add(task_record())
        self.assertEqual(cli.run_task_gw_agent_delegate(
            self.gw_args(first['task_id']), store=self.store,
            route_runner=GwRunner()), 0)
        first_pending = self.store.bound[-1]
        first_final = self.store.get(first['task_id'])['developer']
        # The first Task holds the D6; the retried Task gets its own record.
        record = self.started_task()
        status, _runner = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        retry_pending = self.store.bound[-1]
        self.assertEqual(retry_pending['state'], 'DEVELOPER_PENDING')
        self.assertEqual(set(retry_pending), set(first_pending))
        self.assertEqual(set(retry_pending), MAIN_GW_PENDING_FIELDS)
        retried = self.store.get(record['task_id'])['developer']
        self.assertEqual(set(retried), set(first_final))

    def test_failed_start_recorded_before_this_change_is_retried(self):
        # Built field by field with exactly the fields main writes, not by the
        # delegate of this change; the real dispatch gate and the real TaskStore
        # start-retry rules admit its retry.
        task = task_record()
        task['developer'] = main_failed_developer(task)
        task['completion'] = main_completion(task)
        record = self.store.add(task)
        self.assertEqual(set(record['developer']), MAIN_GW_FAILED_FIELDS)
        self.assertEqual(cli._start_retry_executor(record), D6)
        self.assertEqual(worker_dispatch.task_store_attempts(record, {
            'developer': dict(record['developer'], state='DEVELOPER_PENDING'),
            'start_failures': []}), [('gw-agent', 'START_RETRY')])
        status, _runner = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        self.assert_retried(self.store.get(record['task_id']), record['developer'],
                            record['completion'])

    def test_executor_task_comes_from_the_stored_completion(self):
        record = self.started_task()
        self.assertEqual(cli._start_retry_executor(record), D6)
        # A record that names another D6 than its completion has no executor.
        other = dict(record, developer=dict(record['developer'], executor_task_id='other-d6'))
        self.assertIsNone(cli._start_retry_executor(other))
        self.assert_refused(record['task_id'], 'START_RETRY_D6_CHANGED',
                            executor_task='another-d6')

    # -- the result callback is kept -----------------------------------------

    def test_rebuilt_callback_that_differs_refuses_before_any_write(self):
        record = self.started_task()
        failed = record['developer']
        cases = {
            'callback executor Task': lambda callback: callback.update(
                executor_task_id='another-d6'),
            'evidence executor Task': lambda callback: callback['evidence'].update(
                executor_task_id='another-d6'),
            'evidence branch': lambda callback: callback['evidence'].update(
                branch='feat/another-branch'),
            'evidence contract digest': lambda callback: callback['evidence'].update(
                contract_digest=_sha256('another contract')),
            'evidence session ref': lambda callback: callback['evidence'].update(
                executor_session_ref='Another fixture session'),
            'evidence test policy': lambda callback: callback['evidence'].update(
                test_policy='REMOTE_RECEIPT'),
        }
        for name, change in cases.items():
            with self.subTest(name):
                callback = copy.deepcopy(failed['direct_result_callback'])
                change(callback)
                self.store.force(record['task_id'],
                                 developer=dict(failed, direct_result_callback=callback))
                error = self.assert_refused(record['task_id'], 'START_RETRY_D6_CHANGED')
                self.assertIn('result callback', str(error))
        self.store.force(record['task_id'], developer=failed)

    def test_rebuilt_callback_with_another_test_policy_refuses(self):
        record = self.started_task()
        # The live binding now gives another test policy than the failed start's.
        self.test_policy = 'REMOTE_RECEIPT'
        error = self.assert_refused(record['task_id'], 'START_RETRY_D6_CHANGED')
        self.assertIn('result callback', str(error))

    # -- refusals under the chain locks ----------------------------------

    def test_dirty_d6_refuses_check_6_under_the_chain_lock(self):
        record = self.started_task()
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE',
                                    probe=lambda source_sha, write_paths=None: False)
        self.assertIn('check 6', str(error))

    def test_post_spawn_gw_agent_code_refuses_check_2(self):
        task = self.store.add(task_record())
        self.first_delegate(task['task_id'], code='GW_AGENT_TIMEOUT')
        error = self.assert_refused(task['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 2', str(error))

    def test_record_with_a_field_gw_agent_never_writes_refuses_check_1(self):
        record = self.started_task()
        self.store.force(record['task_id'],
                         developer=dict(record['developer'], dispatch_boundary='PREPARED'))
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 1', str(error))
        self.assertEqual(self.quota_reads, [])

    def test_developer_changed_under_the_chain_lock_refuses_conflict(self):
        record = self.started_task()
        replaced = dict(record['developer'], error_code='DEVELOPER_GW_AGENT_REQUEST_INVALID')

        def gate(args, store, d6_binding, claim):
            store.force(args.task_id, developer=replaced)
            return claim()

        runner = GwRunner()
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
        runner = GwRunner()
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
        runner = GwRunner()
        with self.assertRaises(LLMToolError) as raised:
            cli.run_task_gw_agent_delegate(
                self.gw_args(record['task_id']), store=self.store, route_runner=runner,
                expected_failed_developer=other, d6_unchanged=clean_probe)
        self.assertTrue(str(raised.exception).startswith('START_RETRY_CONFLICT'))
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.store.get(record['task_id']), record)

    def test_route_change_in_the_pm_assignment_refuses(self):
        record = self.started_task()
        assignment = dict(record['pm_assignment'], route='claude')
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
            status, runner = self.retry(record['task_id'],
                                        runner=GwRunner(error='GW_AGENT_PROFILE_INVALID'))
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

    # -- a repair Task re-sends its persisted bound packet ----------------

    def repair_fixture(self):
        root_id = task_store.new_id()
        packet, packet_sha256 = review_packet(root_id, version=1, comment_id=8001)
        task = self.store.add(task_record())
        record = self.first_delegate(task['task_id'], packet=packet)
        # The home LLM delegate persisted the packet at its first claim.
        self.assertEqual(record['repair_packet'], start_failure.canonical(packet))
        self.assertEqual(FakeSite.opened[-1].repair_excerpt, REVIEW_TEXT)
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
        return record, root_id, packet

    def test_repair_task_retry_resends_the_persisted_bound_packet(self):
        record, root_id, packet = self.repair_fixture()
        root_before = self.store.get(root_id)
        sent = []
        real_delegate = cli.run_task_gw_agent_delegate

        def spy(args, **kwargs):
            sent.append(copy.deepcopy(args.repair_packet))
            return real_delegate(args, **kwargs)

        with patch.object(cli, 'run_task_gw_agent_delegate', side_effect=spy):
            status, runner = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(sent, [packet])
        self.assertEqual(start_failure.canonical(sent[0]), record['repair_packet'])
        self.assertEqual(FakeSite.opened[-1].repair_excerpt, REVIEW_TEXT)
        after = self.store.get(record['task_id'])
        self.assert_retried(after, record['developer'], record['completion'])
        self.assertEqual(after['repair_packet'], record['repair_packet'])
        # No repair claim is added or changed.
        self.assertEqual(self.store.get(root_id), root_before)

    def test_repair_packet_bound_to_another_digest_refuses(self):
        record, root_id, _packet = self.repair_fixture()
        root = self.store.get(root_id)
        claims = [dict(root['review_repair_claims'][0],
                       packet_sha256=_sha256('another packet'))]
        self.store.force(root_id, review_repair_claims=claims)
        self.assert_refused(record['task_id'], 'START_RETRY_REPAIR_PACKET_MISMATCH')

    def test_delegate_refuses_a_packet_other_than_the_persisted_one(self):
        record, root_id, _packet = self.repair_fixture()
        other, _digest = review_packet(root_id, version=1, comment_id=8002)
        runner = GwRunner()
        with self.assertRaises(LLMToolError) as raised:
            cli.run_task_gw_agent_delegate(
                self.gw_args(record['task_id'], packet=other), store=self.store,
                route_runner=runner, expected_failed_developer=record['developer'],
                d6_unchanged=clean_probe)
        self.assertTrue(str(raised.exception).startswith(
            'START_RETRY_REPAIR_PACKET_MISMATCH'))
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.store.get(record['task_id']), record)

    def test_repair_task_without_a_persisted_packet_refuses_unavailable(self):
        # A home LLM repair Task recorded before this change has no repair_packet.
        record = self.started_task()
        root = task_record(
            developer={'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'gw-agent',
                       'source_sha': EARLIER_HEAD},
            completion={'state': 'WAITING_EXECUTOR', 'executor_task_id': D6,
                        'evidence': {'source_sha': EARLIER_HEAD, 'result_head': None}},
            review_repair_claims=[repair_claim(record['task_id'],
                                               packet_sha256=_sha256('a packet'))])
        self.store.add(root)
        self.assert_refused(record['task_id'], 'START_RETRY_REPAIR_PACKET_UNAVAILABLE')

    # -- the repair count --------------------------------------------------

    def test_pre_spawn_gw_agent_failure_is_not_counted_as_a_repair(self):
        record = self.started_task()
        self.assertTrue(cli._recorded_start_failure(record))
        task = self.store.add(task_record())
        launched = self.first_delegate(task['task_id'], code='GW_AGENT_TIMEOUT')
        self.assertFalse(cli._recorded_start_failure(launched))
        foreign = dict(record, developer=dict(record['developer'],
                                              dispatch_boundary='PREPARED'))
        self.assertFalse(cli._recorded_start_failure(foreign))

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
