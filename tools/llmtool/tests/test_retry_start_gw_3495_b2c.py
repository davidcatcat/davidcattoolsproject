"""#3495 B2 (home LLM child): `task retry-start` retries a failed gw-agent start.

Design: docs/design/start-failure-retry-2188.md (#3495 Slice B2, home LLM).

What runs for real: run_task_retry_start, run_task_gw_agent_delegate (first
dispatch and retry), _gw_agent_retry_checks, _start_retry_claim and its
callback binding, the start_failure predicates (gw_agent_record_checks,
gw_agent_classify), the dispatch gate (worker_dispatch.
authorize_task_store_change with START_RETRY and _start_retry_valid) and,
in RealStoreTests, the real TaskStore (every write, its field rules and the
D6 binding). RepairPacketTests keep the root Task's review repair claim in
GateStore, which applies the same gate and #2188 TaskStore field rules on
every write, as test_retry_start_agy_3495_b2r does.
What is injected: the home LLM route runner and route object, the gateway
session call site, the live D6 probe (section 2 check 6), the D6 registry
and Git reads, the gateway profile and route config, the Owner policy
decision (worker_dispatch.evaluate, recorded so the dispatch key is
checked), the adapter gate (worker_dispatch.authorize_dispatch, recorded),
the gw-agent hold check and the quota read (recorded), the PM caller check
and the chain lock (passed through, recorded). Every refusal is the
production code's own; no check is disabled.

Test data (Owner #763 A): plain English prose and SHA digests of fixed prose
only. No credential-shaped strings.
"""

import copy
import hashlib
import io
import json
import tempfile
import unittest
from argparse import Namespace
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import start_failure
from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool import worker_dispatch
from llmtool.developer_routes import RouteError, model_family
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, TaskStoreConflict


def _sha1(text):
    return hashlib.sha1(text.encode('utf-8')).hexdigest()


def _sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


D6 = 'home-retry-d6'
HEAD = _sha1('home llm retry start fixture head')
POLICY_SHA = _sha256('home llm retry start fixture policy')
MODEL = 'fixture-home-model'
WRITE = 'docs/home_retry_note.md'
READ = ['docs/home_retry_context.md', WRITE]
ACCEPTANCE = ['The note states the home LLM retry outcome.']
EGRESS = 'Synthetic fixture prose only.'
DATA_CLASS = 'SYNTHETIC'
SESSION_REF = 'home llm retry fixture session'
PR = 3495
FAMILY = 'pr-3495'
REVIEW_TEXT = 'The retry note must say why the first start failed and what was done.'
ROUTE_CONFIG = {
    'profile': {'context_cap_tokens': 32768, 'max_output_tokens': 4096},
    'allowed_data_classes': ['synthetic', 'public_repo'],
    'budgets': {'max_turns': 8, 'max_input_tokens': 200000, 'max_output_tokens': 20000,
                'max_wall_seconds': 600, 'max_tool_result_bytes': 8192,
                'max_sent_bytes': 1048576},
    'package_path': '/nonexistent/home-retry-gateway',
}

# The developer run_task_gw_agent_delegate writes on main at its first claim
# (PENDING): no owner_assignment_ref and no executor_task_id.
MAIN_GW_PENDING_FIELDS = frozenset((
    'assignment_id', 'selection_source', 'state', 'provider_profile',
    'provider_type', 'model', 'backend_session_semantics', 'session_id',
    'source_sha', 'source_sha_binding', 'read_paths', 'write_paths',
    'acceptance', 'context_sha256', 'egress_basis', 'input_bytes',
    'max_tokens', 'artifact_format', 'artifact', 'artifact_sha256', 'usage',
    'error_code', 'execution', 'created_at', 'timeout_seconds',
    'direct_result_callback', 'data_class', 'quota_basis',
))
# ... and after a pre-spawn RouteError: the DISPATCHING record (with its
# model_provenance) saved as DEVELOPER_UNAVAILABLE by persist_failure.
MAIN_GW_FAILED_FIELDS = MAIN_GW_PENDING_FIELDS | {'model_provenance'}


class FakeSite:
    """Injected gateway session call site: a first run with no bound session."""

    opened = []

    def __init__(self, store_root, *, executor_task_id, task_id, repair_excerpt=None,
                 data_class=None):
        self.executor_task_id = executor_task_id
        self.task_id = task_id
        self.repair_excerpt = repair_excerpt
        self.data_class = data_class
        self.is_repair = False

    def __enter__(self):
        FakeSite.opened.append(self)
        return self

    def __exit__(self, *_exc):
        return False

    def route_fields(self):
        return {'session_home': '/nonexistent/home-retry-session', 'session_id': None}

    def check_scope(self, _task_input):
        return None

    def after_result(self, _session_id, _task_input):
        return True


class HomeRunner:
    """Injected home LLM route runner.

    ``error`` raises before the gate and the launch, as run_route does for a
    pre-spawn code. Without it the run re-checks the gate, crosses the launch
    boundary and then fails with ``launched_error`` (a post-spawn code).
    """

    def __init__(self, error=None, launched_error='GW_AGENT_MODEL_ERROR'):
        self.error = error
        self.launched_error = launched_error
        self.calls = []

    def __call__(self, route, request, *, gate, boundary, snapshot, on_launch,
                 max_stdout_bytes, max_stderr_bytes):
        self.calls.append((route, copy.deepcopy(request)))
        if self.error is not None:
            raise RouteError(self.error)
        if gate() is False:
            raise RouteError('GW_AGENT_DISPATCH_DENIED')
        on_launch()
        raise RouteError(self.launched_error)

    @property
    def requests(self):
        return [request for _route, request in self.calls]


def clean_probe(source_sha, write_paths=None):
    return source_sha == HEAD


def dirty_probe(source_sha, write_paths=None):
    return False


def make_task(*, route='gw-agent'):
    """A PM_RESPONDED Task as record-pm stores it for the active PM runtime."""
    task_id, run_id = task_store.new_id(), task_store.new_id()
    prompt = 'Write one short note about the home LLM retry outcome.'
    record = cli._record(
        task_id, run_id, 'pm-' + task_store.new_id(), 'active-pm-runtime', prompt,
        state='PM_RESPONDED', provider_type='active-pm-runtime', model=None,
        backend='ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
        request_sha=hashlib.sha256(prompt.encode()).hexdigest())
    assignment = {'route': route, 'risk': 'LOW', 'goal': 'Write the home LLM retry note.',
                  'acceptance': list(ACCEPTANCE)}
    record.update(
        pm_route_binding={'type': 'active-pm-runtime', 'model': None, 'base_url': None},
        response=json.dumps({'schema_version': 1, 'summary': 'bounded',
                             'developer_assignment': assignment}),
        usage=None, error_code=None,
        pm_assignment={'schema_version': 1, **assignment},
        pm_provenance={'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False,
                       'native_session_id_status': 'UNAVAILABLE',
                       'usage_status': 'UNKNOWN', 'session_restored': False,
                       'automatic_callback': False})
    return record


def review_packet(root_id, *, comment_id=8001):
    """(P, packet_sha256 of P) for one review repair, as review_repair builds them."""
    packet = {
        'task': root_id, 'pr': PR, 'executor_task': D6, 'failed_head': HEAD,
        'version': 1, 'verdict_comment_id': comment_id, 'findings_count': 1,
        'reviewer_text_excerpt_untrusted_data': REVIEW_TEXT,
    }
    return packet, _sha256(start_failure.canonical(packet))


def repair_claim(repair_task_id, *, packet_sha256):
    return {
        'executor_task': D6, 'pr': PR, 'head_sha': HEAD, 'version': 1,
        'attempt': 1, 'family': FAMILY, 'state': 'DISPATCHED',
        'repair_task_id': repair_task_id, 'comment_id': 8001,
        'packet_sha256': packet_sha256, 'claimed_at': '2026-12-06T01:00:00Z',
    }


class GateStore:
    """In-memory Task store that applies the real gate and #2188 rules to each write.

    The same order as TaskStore._update_record and as the GateStore of
    test_retry_start_agy_3495_b2r: the expected fields, the repair_packet
    write-once rule, the dispatch gate (a denial keeps its audit entry), the
    start_failures append rule, then the field validators.
    """

    def __init__(self, root):
        self.root = root
        self.records = {}

    def _seal(self, record):
        body = {key: value for key, value in record.items() if key != 'record_sha256'}
        record['record_sha256'] = hashlib.sha256(json.dumps(
            body, sort_keys=True, ensure_ascii=True).encode('ascii')).hexdigest()
        self.records[record['task_id']] = record
        return copy.deepcopy(record)

    def create(self, record):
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

    def compare_and_update(self, task_id, *, expected, **changes):
        return self._commit(task_id, expected, changes, None)

    def d6_bind_compare_and_update(self, task_id, *, executor_task_id, expected,
                                   d6_unchanged=None, **changes):
        return self._commit(task_id, expected, changes, d6_unchanged)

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


class _HomeRetryBase(unittest.TestCase):
    def make_store(self, base):
        raise NotImplementedError

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        root = base / 'd6'
        (root / '.git').mkdir(parents=True)
        self.root = str(root)
        self.registration = SimpleNamespace(
            task_id=D6, trusted_agent_id='gw-agent-developer', session_ref=SESSION_REF,
            native_session_id=None, root=self.root, common_dir=str(root / '.git'),
            branch='task-branch', source_sha=HEAD)
        self.snapshot = SimpleNamespace(head=HEAD, root=self.root,
                                        common_dir=str(root / '.git'), branch='task-branch')
        self.d6_binding_args = []
        self.evaluated = []
        self.quota_reads = []
        self.hold_reads = 0
        self.adapter_gates = []
        self.chain_claims = []
        self.quota_code = None
        self.hold = None
        self.policy = 'ALLOWED'
        FakeSite.opened = []

        def d6_binding(args):
            self.d6_binding_args.append(args)
            return self.registration, self.snapshot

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

        def hold(_store):
            self.hold_reads += 1
            return self.hold

        def adapter_gate(store, task_id, worker_key, action='DISPATCH'):
            self.adapter_gates.append((task_id, worker_key, action))

        def chain_gate(args, store, d6_binding, claim):
            self.chain_claims.append(args.task_id)
            return claim()

        stack = ExitStack()
        self.addCleanup(stack.close)
        for patcher in (
                patch('llmtool.gw_agent_sessions.sweep_quietly', return_value=None),
                patch.object(cli.worker_availability, 'gw_agent_refusal', side_effect=hold),
                patch.object(cli.worker_availability, 'record_gw_agent_failure',
                             return_value=None),
                patch.object(cli.worker_availability, 'quota_refusal',
                             side_effect=quota_refusal),
                patch.object(cli, '_delegate_d6_binding', side_effect=d6_binding),
                patch.object(cli.task_completion, 'bind_executor_task',
                             side_effect=lambda *a, **k: (self.registration, self.snapshot)),
                patch.object(cli.task_completion, 'read_d6_registration',
                             side_effect=lambda *a, **k: self.registration),
                patch.object(cli.task_completion, 'collect_git_snapshot',
                             side_effect=lambda *a, **k: self.snapshot),
                patch.object(cli, '_delegate_timeout', return_value=600),
                patch.object(cli, 'load_route_config',
                             side_effect=lambda: {'routes': {
                                 'gw-agent': copy.deepcopy(ROUTE_CONFIG)}}),
                patch.object(cli, '_gw_agent_endpoint', return_value=(
                    {'type': 'openai-compatible', 'model': MODEL,
                     'base_url': 'https://gateway.example.invalid'},
                    {'max_tokens': 4096})),
                patch.object(cli, 'installed_gateway_stale', return_value=False),
                patch.object(cli, '_gw_agent_developer_profile', return_value=(MODEL, 'low')),
                patch.object(cli, 'GwAgentRoute', side_effect=lambda config: SimpleNamespace(
                    route='gw-agent', validate_profile=lambda model, effort: None,
                    audit_copy_path=None, _result=None)),
                patch.object(cli, 'for_platform', return_value=object()),
                patch.object(cli, 'cleanup_audit_copies', return_value=None),
                patch.object(cli, '_record_gw_agent_skill_not_delivered', return_value=None),
                patch.object(cli.gw_agent_callsite, 'SessionCallSite', FakeSite),
                patch.object(cli, 'run_task_direct_result_event', return_value=0),
                patch.object(cli, '_task_view',
                             side_effect=lambda record: {'task_id': record['task_id']}),
                # The chain locks and the chain-wide count are covered by
                # test_task_delegate_repair_cap; the claim runs through here.
                patch.object(cli, '_delegate_chain_gate', side_effect=chain_gate),
                patch.object(cli, '_check_delegate_repair_cap', return_value=None),
                patch.object(worker_dispatch, 'evaluate', side_effect=evaluate),
                patch.object(worker_dispatch, 'authorize_dispatch', side_effect=adapter_gate),
                patch('llmtool.pm_caller.check_caller', return_value=None),
                redirect_stdout(io.StringIO())):
            stack.enter_context(patcher)
        self.store = self.make_store(base)

    # -- helpers ---------------------------------------------------------

    def add_task(self, **kwargs):
        record = make_task(**kwargs)
        self.store.create(record)
        return self.store.get(record['task_id'])

    def gw_args(self, task_id, *, packet=None):
        args = Namespace(
            task_id=task_id, mode='direct', context_stdin=False, data_class=DATA_CLASS,
            egress_basis=EGRESS, acceptance=list(ACCEPTANCE), selection_source='PM',
            executor_task=D6, read_path=list(READ), write_path=[WRITE], cwd=self.root,
            timeout=None)
        if packet is not None:
            args.repair_packet = packet
        return args

    def first_delegate(self, task_id, *, packet=None,
                       code='GW_AGENT_CONFIG_INVALID'):
        """Run the real home LLM delegate once with a route that fails before any process."""
        runner = HomeRunner(error=code)
        self.assertEqual(cli.run_task_gw_agent_delegate(
            self.gw_args(task_id, packet=packet), store=self.store,
            route_runner=runner), 1)
        record = self.store.get(task_id)
        self.assertEqual(record['developer']['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(record['developer']['error_code'], 'DEVELOPER_' + code)
        return record

    def started_task(self, **kwargs):
        task = self.add_task(**kwargs)
        return self.first_delegate(task['task_id'])

    def retry(self, task_id, *, runner=None, probe=clean_probe, executor_task=D6):
        runner = HomeRunner() if runner is None else runner
        status = cli.run_task_retry_start(
            Namespace(task_id=task_id, executor_task=executor_task,
                      pm_session='pm-home-retry-caller'),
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
        # The route never changes.
        self.assertEqual(developer['provider_profile'], 'gw-agent')
        self.assertEqual(developer['provider_type'], 'gw-agent-cli')
        self.assertNotEqual(developer['assignment_id'], failed['assignment_id'])
        self.assertNotEqual(developer['session_id'], failed['session_id'])
        for field in ('source_sha', 'read_paths', 'write_paths', 'acceptance',
                      'egress_basis', 'selection_source', 'data_class'):
            self.assertEqual(developer[field], failed[field], field)
        self.assertNotIn('executor_task_id', developer)
        self.assertNotIn('owner_assignment_ref', developer)
        self.assertEqual(record['completion'], completion)
        entry = record['start_failures'][-1]
        self.assertEqual(entry['failed_developer'], failed)
        self.assertEqual(entry['retry_assignment_id'], developer['assignment_id'])
        self.assertEqual(entry['d6_head'], HEAD)
        audit = record['dispatch_audit']
        start = [item for item in audit if item['action'] == 'START_RETRY']
        self.assertEqual((start[-1]['worker_key'], start[-1]['decision']),
                         ('gw-agent', 'ALLOWED'))
        self.assertEqual(start[-1]['assignment_id'], developer['assignment_id'])
        # The retry rebinds the D6 recorded at the failed start.
        self.assertEqual(self.d6_binding_args[-1].cwd, self.root)
        self.assertEqual(self.d6_binding_args[-1].executor_task, D6)


class RealStoreTests(_HomeRetryBase):
    """Every Task write goes through the real TaskStore."""

    def make_store(self, base):
        return TaskStore(base / 'tasks')

    # -- the command drives the home LLM delegate -------------------------

    def test_failed_home_llm_start_is_retried_through_the_home_llm_delegate(self):
        record = self.started_task()
        failed, completion = record['developer'], record['completion']
        self.chain_claims.clear()
        with patch.object(cli, 'run_task_claude_delegate') as claude, \
                patch.object(cli, 'run_task_agy_delegate') as agy:
            status, runner = self.retry(record['task_id'])
        claude.assert_not_called()
        agy.assert_not_called()
        # The retried run launched and then failed after the spawn.
        self.assertEqual(status, 1)
        self.assertEqual(len(runner.calls), 1)
        route, request = runner.calls[0]
        self.assertEqual(route.route, 'gw-agent')
        self.assertEqual(request['expected_head'], HEAD)
        self.assertEqual(request['write_paths'], [WRITE])
        self.assertEqual(request['task']['data_class'], 'synthetic')
        self.assertEqual(FakeSite.opened[-1].data_class, DATA_CLASS)
        self.assertIsNone(FakeSite.opened[-1].repair_excerpt)
        # The claim ran under the chain gate, once.
        self.assertEqual(self.chain_claims, [record['task_id']])
        self.assertEqual(self.adapter_gates[-1], (record['task_id'], 'gw-agent', 'DISPATCH'))
        after = self.store.get(record['task_id'])
        self.assertEqual(after['developer']['error_code'], 'DEVELOPER_GW_AGENT_MODEL_ERROR')
        self.assert_retried(after, failed, completion)
        self.assertEqual(len(after['start_failures']), 1)
        self.assertEqual(after['start_failures'][0]['record_sha256'], record['record_sha256'])
        self.assertNotIn('repair_packet', after)

    def test_retry_uses_the_home_llm_dispatch_key_hold_and_quota_gate(self):
        record = self.started_task()
        self.evaluated.clear()
        self.quota_reads.clear()
        self.hold_reads = 0
        status, _runner = self.retry(record['task_id'])
        self.assertEqual(status, 1)
        task_id = record['task_id']
        # The gw-agent key is the llmtool Task, never the D6, and never
        # another route's key.
        self.assertIn(('gw-agent', None, task_id), self.evaluated)
        self.assertTrue(all(worker == 'gw-agent' and owner_ref is None and key == task_id
                            for worker, owner_ref, key in self.evaluated), self.evaluated)
        self.assertEqual(self.quota_reads,
                         [('gw-agent', {'owner_assignment_ref': None,
                                        'policy_task_id': task_id})])
        # The command's own hold check, then the delegate's first-dispatch one.
        self.assertEqual(self.hold_reads, 2)

    def test_gw_agent_hold_refuses_before_any_write(self):
        record = self.started_task()
        self.hold = 'GW_AGENT_PAUSED'
        error = self.assert_refused(record['task_id'], 'GW_AGENT_PAUSED')
        self.assertEqual(str(error), 'GW_AGENT_PAUSED: gw-agent dispatch is held; '
                                     'no Task or D6 write was made')
        self.assertEqual(self.quota_reads, [])

    def test_unrecorded_hold_refusal_explains_the_probe_and_recovery(self):
        record = self.started_task()
        self.hold = 'WORKER_GW_AGENT_HOLD_UNRECORDED'
        error = self.assert_refused(
            record['task_id'], 'WORKER_GW_AGENT_HOLD_UNRECORDED')
        self.assertEqual(
            str(error),
            'WORKER_GW_AGENT_HOLD_UNRECORDED: gw-agent dispatch is held; '
            'no Task or D6 write was made. An earlier home LLM run ended with '
            'a failure that is not yet resolved. A passing probe counts for 30 '
            'minutes only; run the probe command llmtool task gw-agent-probe '
            'once and delegate again within that time, and after one successful '
            'home LLM run the hold no longer applies.')
        self.assertEqual(self.quota_reads, [])

    def test_paused_home_llm_policy_refuses_before_any_write(self):
        record = self.started_task()
        self.policy = 'PAUSED'
        error = self.assert_refused(record['task_id'], 'worker dispatch denied',
                                    error=worker_dispatch.WorkerDispatchDenied)
        self.assertEqual(error.dispatch_code, 'OWNER_PAUSED')
        self.assertEqual(self.evaluated[-1], ('gw-agent', None, record['task_id']))

    def test_home_llm_quota_fail_refuses_before_any_write(self):
        record = self.started_task()
        self.quota_code = 'WORKER_QUOTA_FAIL'
        error = self.assert_refused(record['task_id'], 'WORKER_QUOTA_FAIL')
        self.assertIn('for gw-agent is FAIL', str(error))

    # -- the developer record and the failed record main writes ----------

    def test_first_claim_writes_exactly_the_main_fields(self):
        task = self.add_task()
        bound = []
        real_bind = self.store.d6_bind_compare_and_update

        def recording_bind(task_id, **kwargs):
            bound.append(copy.deepcopy(kwargs.get('developer')))
            return real_bind(task_id, **kwargs)

        with patch.object(self.store, 'd6_bind_compare_and_update',
                          side_effect=recording_bind):
            record = self.first_delegate(task['task_id'])
            self.assertEqual(set(bound[0]), MAIN_GW_PENDING_FIELDS)
            self.assertEqual(set(record['developer']), MAIN_GW_FAILED_FIELDS)
            self.assertNotIn('owner_assignment_ref', record['developer'])
            self.assertNotIn('executor_task_id', record['developer'])
            status, _runner = self.retry(record['task_id'])
        self.assertEqual(status, 1)
        # The retry claim writes a developer with the same fields as a first one.
        self.assertEqual(bound[-1]['state'], 'DEVELOPER_PENDING')
        self.assertEqual(set(bound[-1]), MAIN_GW_PENDING_FIELDS)

    def test_failed_start_recorded_before_this_change_is_retried(self):
        # The failed start is written field by field, through the real store,
        # exactly as the home LLM delegate on main writes it: the PENDING
        # claim, the DISPATCHING write, then persist_failure's record. None of
        # it comes from the delegate of this change.
        task = self.add_task()
        task_id = task['task_id']
        evidence = {
            'task_id': task_id, 'run_id': task['run_id'],
            'contract_digest': task['task_binding']['contract_digest'],
            'executor_identity': 'gw-agent-developer', 'executor_session_ref': SESSION_REF,
            'executor_native_session_id': None, 'executor_native_session': 'UNKNOWN',
            'execution_mode': 'DIRECT_D6', 'root': self.registration.root,
            'common_dir': self.registration.common_dir, 'branch': 'task-branch',
            'source_sha': HEAD, 'result_head': None}
        completion = {
            'state': 'WAITING_EXECUTOR', 'executor_task_id': D6, 'reviewer_task_id': None,
            'evidence': dict(evidence), 'missing_gates': [], 'pm_dispatch': 'NOT_STARTED',
            'pm_response': None, 'pm_recommendation': None, 'pm_usage': None,
            'pm_error_code': None}
        pending = {
            'assignment_id': task_store.new_id(), 'selection_source': 'PM',
            'state': 'DEVELOPER_PENDING', 'provider_profile': 'gw-agent',
            'provider_type': None, 'model': None,
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-' + task_store.new_id(), 'source_sha': HEAD,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED', 'read_paths': list(READ),
            'write_paths': [WRITE], 'acceptance': list(ACCEPTANCE),
            'context_sha256': _sha256('home llm fixture prompt'), 'egress_basis': EGRESS,
            'input_bytes': 2048, 'max_tokens': None, 'artifact_format': 'unified_diff',
            'artifact': None, 'artifact_sha256': None, 'usage': None, 'error_code': None,
            'execution': None, 'created_at': '2026-12-06T00:00:00Z', 'timeout_seconds': 600,
            'direct_result_callback': {
                'state': 'WAITING_EXECUTOR', 'executor_task_id': D6,
                'evidence': dict(evidence, executor_task_id=D6,
                                 verification_state='NOT_STARTED',
                                 test_policy=cli._remote_receipt_test_policy(
                                     task, read_paths=list(READ))),
                'missing_gates': [], 'pm_dispatch': 'NOT_STARTED', 'pm_response': None,
                'pm_recommendation': None, 'pm_usage': None, 'pm_error_code': None},
            'data_class': DATA_CLASS, 'quota_basis': cli._unknown_quota_basis('gw-agent'),
        }
        self.assertEqual(set(pending), MAIN_GW_PENDING_FIELDS)
        self.store.d6_bind_compare_and_update(
            task_id, executor_task_id=D6,
            expected={'schema_version': 2, 'state': 'PM_RESPONDED', 'developer': None,
                      'completion': None}, developer=pending, completion=completion)
        pending = self.store.get(task_id)['developer']
        self.assertEqual(set(pending), MAIN_GW_PENDING_FIELDS)
        dispatching = dict(pending, state='DEVELOPER_DISPATCHING',
                           provider_type='gw-agent-cli', model=MODEL,
                           model_provenance={
                               'requested_model': MODEL, 'resolved_model': MODEL,
                               'model_source': 'UNKNOWN', 'model_family': model_family(MODEL),
                               'provider_model': None})
        self.store.compare_and_update(task_id, expected={'developer': pending},
                                      developer=dispatching)
        dispatching = self.store.get(task_id)['developer']
        failed = dict(dispatching, state='DEVELOPER_UNAVAILABLE',
                      error_code='DEVELOPER_GW_AGENT_CREDENTIAL_MISSING')
        self.store.compare_and_update(task_id, expected={'developer': dispatching},
                                      developer=failed)
        record = self.store.get(task_id)
        self.assertEqual(set(record['developer']), MAIN_GW_FAILED_FIELDS)
        self.assertTrue(start_failure.gw_agent_record_checks(record).start_failure)
        self.assertEqual(cli._start_retry_executor(record), D6)
        status, runner = self.retry(task_id)
        self.assertEqual(status, 1)
        self.assertEqual(len(runner.calls), 1)
        # Admitted by the real dispatch gate inside the real TaskStore write.
        self.assert_retried(self.store.get(task_id), record['developer'],
                            record['completion'])

    # -- refusals ---------------------------------------------------------

    def test_executor_task_comes_from_the_stored_completion(self):
        record = self.started_task()
        self.assertEqual(cli._start_retry_executor(record), D6)
        other = dict(record, developer=dict(record['developer'], executor_task_id='other-d6'))
        self.assertIsNone(cli._start_retry_executor(other))
        self.assert_refused(record['task_id'], 'START_RETRY_D6_CHANGED',
                            executor_task='another-d6')

    def test_dirty_d6_refuses_check_6_under_the_chain_lock(self):
        record = self.started_task()
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE',
                                    probe=dirty_probe)
        self.assertIn('check 6', str(error))

    def test_post_spawn_home_llm_code_refuses_check_2(self):
        task = self.add_task()
        runner = HomeRunner()
        self.assertEqual(cli.run_task_gw_agent_delegate(
            self.gw_args(task['task_id']), store=self.store, route_runner=runner), 1)
        self.assertEqual(self.store.get(task['task_id'])['developer']['error_code'],
                         'DEVELOPER_GW_AGENT_MODEL_ERROR')
        error = self.assert_refused(task['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 2', str(error))

    def test_rebuilt_callback_with_another_test_policy_refuses_before_any_write(self):
        record = self.started_task()
        stored = record['developer']['direct_result_callback']['evidence']['test_policy']
        other = 'REMOTE_RECEIPT' if stored == 'LOCAL' else 'LOCAL'
        with patch.object(cli, '_remote_receipt_test_policy', return_value=other):
            error = self.assert_refused(record['task_id'], 'START_RETRY_CONFLICT')
        self.assertIn('result callback', str(error))

    def test_rebuilt_callback_with_another_binding_refuses_before_any_write(self):
        record = self.started_task()
        real_callback = cli._direct_result_callback
        changes = {
            'contract_digest': lambda callback: callback['evidence'].__setitem__(
                'contract_digest', _sha256('another fixture contract')),
            'evidence executor': lambda callback: callback['evidence'].__setitem__(
                'executor_task_id', 'other-d6'),
            'callback executor': lambda callback: callback.__setitem__(
                'executor_task_id', 'other-d6'),
        }
        for name, change in changes.items():
            with self.subTest(change=name):
                def rebuilt(*args, _change=change, **kwargs):
                    callback = real_callback(*args, **kwargs)
                    _change(callback)
                    return callback

                with patch.object(cli, '_direct_result_callback', side_effect=rebuilt):
                    error = self.assert_refused(record['task_id'], 'START_RETRY_CONFLICT')
                self.assertIn('result callback', str(error))

    def test_third_start_failure_goes_to_the_pm(self):
        record = self.started_task()
        for number in (1, 2):
            status, runner = self.retry(
                record['task_id'], runner=HomeRunner(error='GW_AGENT_CREDENTIAL_MISSING'))
            self.assertEqual(status, 1)
            self.assertEqual(len(runner.calls), 1)
            after = self.store.get(record['task_id'])
            self.assertEqual(len(after['start_failures']), number)
            self.assertEqual(after['developer']['error_code'],
                             'DEVELOPER_GW_AGENT_CREDENTIAL_MISSING')
            self.assertEqual(after['developer']['provider_profile'], 'gw-agent')
        self.assert_refused(record['task_id'], 'START_RETRY_LIMIT_REACHED')
        audit = self.store.get(record['task_id'])['dispatch_audit']
        self.assertEqual(sum(1 for item in audit if item['action'] == 'START_RETRY' and
                             item['decision'] == 'ALLOWED'), 2)

    # -- the first claim persists the repair packet -----------------------

    def test_first_claim_persists_the_validated_repair_packet(self):
        task = self.add_task()
        packet, _digest = review_packet(task_store.new_id())
        record = self.first_delegate(task['task_id'], packet=packet)
        self.assertEqual(record['repair_packet'], start_failure.canonical(packet))
        self.assertEqual(FakeSite.opened[-1].repair_excerpt, REVIEW_TEXT)
        self.assertEqual(set(record['developer']), MAIN_GW_FAILED_FIELDS)

    # -- the repair count --------------------------------------------------

    def test_pre_spawn_home_llm_failure_is_not_counted_as_a_repair(self):
        record = self.started_task()
        self.assertTrue(cli._recorded_start_failure(record))
        task = self.add_task()
        runner = HomeRunner()
        cli.run_task_gw_agent_delegate(self.gw_args(task['task_id']), store=self.store,
                                       route_runner=runner)
        launched = self.store.get(task['task_id'])
        self.assertEqual(launched['developer']['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertFalse(cli._recorded_start_failure(launched))


class RepairPacketTests(_HomeRetryBase):
    """A repair Task re-sends its persisted packet; the root claim is kept in GateStore."""

    def make_store(self, base):
        return GateStore(base / 'tasks')

    def repair_fixture(self):
        root = make_task()
        packet, packet_sha256 = review_packet(root['task_id'])
        task = self.add_task()
        record = self.first_delegate(task['task_id'], packet=packet)
        self.assertEqual(record['repair_packet'], start_failure.canonical(packet))
        root['review_repair_claims'] = [repair_claim(record['task_id'],
                                                     packet_sha256=packet_sha256)]
        self.store.create(root)
        return record, root['task_id'], packet

    def test_repair_task_retry_resends_the_persisted_bound_packet(self):
        record, root_id, packet = self.repair_fixture()
        root_before = self.store.get(root_id)
        FakeSite.opened = []
        status, runner = self.retry(record['task_id'])
        self.assertEqual(status, 1)
        self.assertEqual(len(runner.calls), 1)
        # The retried run gets the bound packet's reviewer text again.
        self.assertEqual([site.repair_excerpt for site in FakeSite.opened],
                         [packet['reviewer_text_excerpt_untrusted_data']])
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
        other, _digest = review_packet(root_id, comment_id=8002)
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

    def test_retry_without_a_persisted_packet_refuses_a_packet(self):
        record = self.started_task()
        packet, _digest = review_packet(task_store.new_id())
        runner = HomeRunner()
        with self.assertRaises(LLMToolError) as raised:
            cli.run_task_gw_agent_delegate(
                self.gw_args(record['task_id'], packet=packet), store=self.store,
                route_runner=runner, expected_failed_developer=record['developer'],
                d6_unchanged=clean_probe)
        self.assertTrue(str(raised.exception).startswith(
            'START_RETRY_REPAIR_PACKET_MISMATCH'))
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.store.get(record['task_id']), record)

    def test_packet_the_store_would_not_keep_is_not_persisted(self):
        # A packet outside the store's rules (here through an injected
        # validator) leaves no repair_packet; the first dispatch goes on.
        task = self.add_task()
        runner = HomeRunner(error='GW_AGENT_CONFIG_INVALID')
        with patch.object(cli, '_validate_repair_packet', side_effect=lambda value: value):
            cli.run_task_gw_agent_delegate(
                self.gw_args(task['task_id'],
                             packet={'reviewer_text_excerpt_untrusted_data': REVIEW_TEXT}),
                store=self.store, route_runner=runner)
        self.assertEqual(len(runner.calls), 1)
        record = self.store.get(task['task_id'])
        self.assertNotIn('repair_packet', record)
        self.assertEqual(record['developer']['error_code'],
                         'DEVELOPER_GW_AGENT_CONFIG_INVALID')

    # -- conflicts and the route ------------------------------------------

    def test_developer_changed_under_the_chain_lock_refuses_conflict(self):
        record = self.started_task()
        replaced = dict(record['developer'], error_code='DEVELOPER_GW_AGENT_REQUEST_INVALID')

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

    def test_route_change_in_the_pm_assignment_refuses(self):
        record = self.started_task()
        assignment = dict(record['pm_assignment'], route='agy')
        self.store.force(record['task_id'], pm_assignment=assignment)
        self.assert_refused(record['task_id'], 'no matching low-risk gw-agent')

    def test_home_llm_record_its_delegate_never_writes_refuses_check_1(self):
        record = self.started_task()
        for name, change in (('lowercase data class', {'data_class': 'synthetic'}),
                             ('no data class', None),
                             ('direct-child boundary', {'dispatch_boundary': 'PREPARED'})):
            with self.subTest(case=name):
                developer = dict(record['developer'])
                if change is None:
                    del developer['data_class']
                else:
                    developer.update(change)
                self.store.force(record['task_id'], developer=developer)
                current = self.store.get(record['task_id'])
                # The Slice A predicate alone admits it; the command does not.
                self.assertTrue(start_failure.gw_agent_record_checks(current).start_failure)
                self.assertEqual(cli._gw_agent_retry_checks(current).failed_check, 1)
                error = self.assert_refused(record['task_id'],
                                            'START_RETRY_NOT_START_FAILURE')
                self.assertIn('check 1', str(error))

    # -- other routes are unchanged ------------------------------------------

    def test_failed_opencode_start_is_refused_as_on_main(self):
        record = self.started_task(route='gw-agent')
        failed = dict(record['developer'], provider_profile='opencode',
                      provider_type='opencode-cli', error_code='OPENCODE_CONFIG_INVALID')
        del failed['data_class']
        self.store.force(record['task_id'], developer=failed,
                         pm_assignment=dict(record['pm_assignment'], route='opencode'))
        with patch.object(cli, 'run_task_gw_agent_delegate') as gw_agent:
            error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE')
        gw_agent.assert_not_called()
        self.assertIn('check 1', str(error))
        self.assertEqual(self.quota_reads, [])


if __name__ == '__main__':
    unittest.main()
