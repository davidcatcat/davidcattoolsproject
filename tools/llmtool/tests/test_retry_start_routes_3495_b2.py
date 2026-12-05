"""#3495 Slice B2: ``task retry-start`` for AGY and gw-agent routes.

Design: docs/design/start-failure-retry-2188.md (#3495 Slice B2).
Drives ``cli.run_task_retry_start`` itself for both AGY and gw-agent, plus
``_recorded_start_failure`` in ``_check_delegate_repair_cap``, Claude
unchanged behaviour, and OpenCode refusal.

What runs for real: run_task_retry_start, _start_retry_claim,
run_task_agy_delegate, run_task_gw_agent_delegate, _recorded_start_failure,
start_failure classifiers, worker_dispatch.authorize_task_store_change
(including START_RETRY), worker_dispatch.authorize_dispatch, and the
#2188 TaskStore field rules via GateStore.
What is injected: route_runner, d6_unchanged probe, D6 binding/Git reads,
route/gateway config & profiles, Boundary, SessionCallSite, pm_caller,
worker_dispatch.evaluate, quota/availability checks, and chain locks.

Test data (Owner #763 A): plain English prose and SHA digests only.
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

from llmtool import lineage_counts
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


D6 = 'retry-start-b2-d6'
HEAD = _sha1('retry start b2 fixture head')
EARLIER_HEAD = _sha1('retry start b2 earlier head')
CONTRACT = _sha256('retry start b2 fixture contract')
PM_SESSION = 'pm-retry-start-b2'
ROOT = '/nonexistent/retry-start-b2-d6'
COMMON = '/nonexistent/retry-start-b2-common'
BRANCH = 'feat/retry-start-b2'
WRITE = 'docs/retry_note.md'
READ = ['docs/retry_context.md', WRITE]
ACCEPTANCE = ['The note states the retry outcome.']
EGRESS = 'Synthetic fixture prose only.'
DIFF = ('diff --git a/docs/retry_note.md b/docs/retry_note.md\n'
        '--- a/docs/retry_note.md\n+++ b/docs/retry_note.md\n'
        '@@ -1 +1 @@\n-Old note.\n+New note.\n')
CARD = '\nREQUIRED_SKILL_BEGIN path=card\nFixture rules.\nREQUIRED_SKILL_END path=card'
PR = 3495
FAMILY = 'pr-3495'
REVIEW_PROSE = 'Reviewer finding: add the missing boundary check and test.'
REPORT_PROSE = 'Root cause: configuration check ran after dispatch.'

SNAPSHOT = SimpleNamespace(head=HEAD, root=ROOT, common_dir=COMMON, branch=BRANCH)


def _registration(agent_id):
    return SimpleNamespace(
        task_id=D6, trusted_agent_id=agent_id, session_ref='Retry b2 fixture session',
        native_session_id=None, root=ROOT, common_dir=COMMON, branch=BRANCH, source_sha=HEAD)


def _policy_decision(worker_key, allowed=True, reason='OWNER_POLICY_ALLOWED'):
    return worker_dispatch.PolicyDecision(
        worker_key, allowed, reason, _sha256('b2 policy fixture'))


class GateStore:
    """In-memory Task store applying the real dispatch gate and #2188 rules."""

    root = '/nonexistent/retry-start-b2-store'

    def __init__(self):
        self.records = {}
        self.before_bind = None
        self.binds = 0

    def _seal(self, record):
        body = {key: value for key, value in record.items() if key != 'record_sha256'}
        record['record_sha256'] = hashlib.sha256(json.dumps(
            body, sort_keys=True, ensure_ascii=True).encode('ascii')).hexdigest()
        self.records[record['task_id']] = record
        return copy.deepcopy(record)

    def add(self, record):
        return self._seal(copy.deepcopy(record))

    def force(self, task_id, **changes):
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

    def prepare_direct_dispatch(self, task_id, *, expected_developer, developer):
        return self._commit(task_id, {'developer': expected_developer},
                            {'developer': developer}, None)

    def d6_bind_compare_and_update(self, task_id, *, executor_task_id, expected,
                                   d6_unchanged=None, **changes):
        self.binds += 1
        if self.before_bind is not None:
            self.before_bind(self, task_id)
        return self._commit(task_id, expected, changes, d6_unchanged)

    def append_dispatch_audit(self, task_id, entry, *, expected=None):
        current = self.get(task_id)
        if expected is not None and any(current.get(key) != value
                                        for key, value in expected.items()
                                        if key != 'dispatch_audit'):
            raise TaskStoreConflict()
        audit = list(current.get('dispatch_audit', []))
        return self._commit(task_id, None, {'dispatch_audit': audit + [entry]}, None)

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


class Route:
    """Injected route runner: records each request; raises a route code or succeeds."""

    def __init__(self, error=None, *, model='test-model'):
        self.error = error
        self.model = model
        self.requests = []

    def __call__(self, route, request, *, gate, boundary, snapshot, **kwargs):
        self.requests.append(dict(request))
        if self.error is not None:
            raise RouteError(self.error)
        return SimpleNamespace(
            session_id='a' * 32, exit_code=0,
            stdout_sha256=_sha256('retry b2 output'), elapsed_ms=1200,
            cleanup_status='CONFIRMED', usage=None, provider_evidence=None,
            model=self.model, summary='Updated note.')


class Boundary:
    def prepare(self, root, paths, state_dirs=()):
        return ('fixture-policy', True)

    def verify(self, root, paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': _sha256('fixture boundary')}


class FakeCallSite:
    """In-memory replacement for gw_agent_callsite.SessionCallSite."""

    recorded_excerpts = []

    def __init__(self, store_root, *, executor_task_id, task_id,
                 repair_excerpt=None, data_class=None):
        self.repair_excerpt = repair_excerpt
        self.is_repair = False
        self.findings = []
        self.gateway_task_id = task_id
        FakeCallSite.recorded_excerpts.append(repair_excerpt)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False

    def route_fields(self):
        return {'session_home': '/nonexistent/gw-home', 'session_id': None}

    def check_scope(self, task_input):
        return None

    def after_result(self, result_session_id, task_input):
        return True


def clean_probe(source_sha, write_paths=None):
    return source_sha == HEAD


def task_record(route='agy', **extra):
    task_id = task_store.new_id()
    record = {
        'schema_version': 2, 'task_id': task_id, 'run_id': task_store.new_id(),
        'pm_session_id': PM_SESSION, 'state': 'PM_RESPONDED',
        'request': 'Write one short note about the retry outcome.',
        'response': '{"summary":"Write the retry note."}',
        'task_binding': {'task_id': task_id, 'contract_digest': CONTRACT},
        'pm_assignment': {'route': route, 'risk': 'LOW',
                          'goal': 'Write the retry note.', 'acceptance': list(ACCEPTANCE)},
        'developer': None, 'completion': None,
        'created_at': '2026-12-05T00:00:00Z', 'updated_at': '2026-12-05T00:00:00Z',
    }
    record.update(extra)
    return record


def review_packet(root_id, *, version=1, comment_id=7001, report=None):
    packet = {
        'task': root_id, 'pr': PR, 'executor_task': D6, 'failed_head': HEAD,
        'version': version, 'verdict_comment_id': comment_id, 'findings_count': 1,
        'reviewer_text_excerpt_untrusted_data': REVIEW_PROSE,
    }
    base_sha256 = _sha256(start_failure.canonical(packet))
    if report is not None:
        packet['high_debug_report_untrusted_data'] = report[:6000]
        packet['high_debug_report_sha256'] = _sha256(report)
    return packet, base_sha256


def repair_claim(repair_task_id, *, attempt=1, version=1, comment_id=7001,
                 packet_sha256, state='DISPATCHED', report_sha256=None):
    claim = {
        'executor_task': D6, 'pr': PR, 'head_sha': HEAD, 'version': version,
        'attempt': attempt, 'family': FAMILY, 'state': state,
        'repair_task_id': repair_task_id, 'comment_id': comment_id,
        'packet_sha256': packet_sha256, 'claimed_at': f'2026-12-05T0{attempt}:00:00Z',
    }
    if report_sha256 is not None:
        claim['high_debug_report_sha256'] = report_sha256
    return claim


def root_record(claims, high_debug=()):
    return task_record(
        developer={'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'agy',
                   'executor_task_id': D6, 'source_sha': EARLIER_HEAD},
        completion={'state': 'WAITING_EXECUTOR', 'executor_task_id': D6,
                    'evidence': {'source_sha': EARLIER_HEAD, 'result_head': None}},
        review_repair_claims=list(claims), high_debug=list(high_debug))


class RetryStartRoutesB2Tests(unittest.TestCase):
    def setUp(self):
        FakeCallSite.recorded_excerpts = []
        self.evaluate_calls = []
        self.quota_calls = []

        def fake_evaluate(worker_key, owner_assignment_ref=None, task_id=None):
            self.evaluate_calls.append((worker_key, owner_assignment_ref, task_id))
            return _policy_decision(worker_key)

        def fake_quota_gate(store, provider, *, owner_assignment_ref=None,
                            policy_task_id=None, **kwargs):
            worker = worker_dispatch.worker_key_for(provider)
            self.quota_calls.append((provider, worker, owner_assignment_ref, policy_task_id))
            return None, {
                'worker_key': worker, 'status': 'NO_OBSERVATION',
                'observation': None, 'unknown_reason': None,
            }

        route_config = {
            'routes': {
                'agy': {
                    'denied_dirs': [], 'executable': 'agy', 'max_prompt_bytes': 65536,
                },
                'claude': {'denied_dirs': []},
                'gw-agent': {
                    'profile': {'context_cap_tokens': 32768, 'max_output_tokens': 4096},
                    'allowed_data_classes': ['synthetic'],
                    'budgets': {
                        'max_turns': 8, 'max_input_tokens': 100000,
                        'max_output_tokens': 8192, 'max_wall_seconds': 300,
                        'max_tool_result_bytes': 4096, 'max_sent_bytes': 65536,
                    },
                    'package_path': '/nonexistent/gw',
                },
            }
        }

        def d6_binding(args):
            agent = ('agy' if getattr(args, 'provider', None) == 'agy'
                     else 'claude-developer' if getattr(args, 'provider', None) == 'claude'
                     else 'gw-agent')
            return _registration(agent), SNAPSHOT

        self._real_check_delegate_repair_cap = cli._check_delegate_repair_cap
        stack = ExitStack()
        self.addCleanup(stack.close)
        for patcher in (
                patch.object(cli, '_delegate_d6_binding', side_effect=d6_binding),
                patch.object(cli.task_completion, 'validate_task_binding', return_value=None),
                patch.object(cli.task_completion, 'bind_executor_task',
                             side_effect=lambda *a, **kw: (_registration('agy'), SNAPSHOT)),
                patch.object(cli.task_completion, 'read_d6_registration',
                             side_effect=lambda *a, **kw: _registration('agy')),
                patch.object(cli.task_completion, 'collect_git_snapshot', return_value=SNAPSHOT),
                patch.object(cli.task_completion, '_worktree_diff',
                             return_value=([WRITE], DIFF.encode('utf-8'))),
                patch.object(cli, '_delegate_timeout', return_value=600),
                patch.object(cli, 'load_route_config', return_value=route_config),
                patch.object(cli, '_agy_developer_profile',
                             return_value=('agy-test-model', 'medium')),
                patch.object(cli, '_claude_developer_profile',
                             return_value=('claude-test-model', 'medium', '/nonexistent/cfg')),
                patch.object(cli, '_gw_agent_endpoint', return_value=(
                    {'type': 'openai-compatible', 'model': 'gw-agent-test-model',
                     'base_url': 'https://gateway.example.com'},
                    {'max_tokens': 2048})),
                patch.object(cli, '_gw_agent_developer_profile',
                             return_value=('gw-agent-test-model', 'low')),
                patch.object(cli, 'installed_gateway_stale', return_value=False),
                patch.object(cli.repair_policy, 'gw_agent_max_turns', return_value=8),
                patch.object(cli.shutil, 'which', return_value='/nonexistent/bin/tool'),
                patch.object(cli, 'AgyRoute', side_effect=lambda config: SimpleNamespace()),
                patch.object(cli, '_DiagnosedClaudeRoute',
                             side_effect=lambda config: SimpleNamespace()),
                patch.object(cli, 'GwAgentRoute', side_effect=lambda config: SimpleNamespace(
                    validate_profile=lambda m, e: None,
                    audit_copy_path='/nonexistent/audit.jsonl',
                    _result={'audit_sha256': _sha256('audit')})),
                patch('llmtool.gw_agent_sessions.sweep_quietly', return_value=None),
                patch.object(cli.gw_agent_callsite, 'SessionCallSite', FakeCallSite),
                patch.object(cli, '_bind_direct_native_session', return_value=True),
                patch.object(cli, 'for_platform', return_value=Boundary()),
                patch.object(cli, '_developer_card_prefix',
                             return_value=(CARD, _sha256(CARD))),
                patch.object(cli, '_record_skill_delivery', return_value=None),
                patch.object(cli, 'resolve_route_max_diff_bytes', return_value=1 << 20),
                patch.object(cli, 'resolve_route_max_prompt_bytes', return_value=65536),
                patch.object(cli, 'run_task_direct_result_event', return_value=0),
                patch.object(cli, '_task_view',
                             side_effect=lambda record: {'task_id': record['task_id']}),
                patch.object(cli, '_delegate_chain_gate',
                             side_effect=lambda args, store, d6_binding, claim: claim()),
                patch.object(cli, '_check_delegate_repair_cap', return_value=None),
                patch.object(cli, '_quota_gate', side_effect=fake_quota_gate),
                patch.object(cli.worker_availability, 'gw_agent_refusal', return_value=None),
                patch.object(cli.worker_availability, 'observe', return_value=None),
                patch.object(worker_dispatch, 'evaluate', side_effect=fake_evaluate),
                patch('llmtool.pm_caller.check_caller', return_value=None),
                redirect_stdout(io.StringIO())):
            stack.enter_context(patcher)
        self.store = GateStore()

    def _bind_for(self, agent_id):
        reg = _registration(agent_id)
        return (patch.object(cli.task_completion, 'bind_executor_task',
                             return_value=(reg, SNAPSHOT)),
                patch.object(cli.task_completion, 'read_d6_registration',
                             return_value=reg))

    def _start_failed_task(self, profile, *, packet=None, code=None):
        task = self.store.add(task_record(route=profile))
        if code is None:
            code = ('AGY_CONFIG_INVALID' if profile == 'agy'
                    else 'GW_AGENT_CONFIG_INVALID' if profile == 'gw-agent'
                    else 'CLAUDE_CONFIG_INVALID')
        route = Route(error=code, model=f'{profile}-test-model')
        args = Namespace(
            task_id=task['task_id'], provider=profile, mode='direct',
            selection_source='PM', executor_task=D6,
            read_path=list(READ), write_path=[WRITE],
            acceptance=list(ACCEPTANCE), egress_basis=EGRESS, owner_ref=None,
            repair_packet=packet, context_stdin=False, timeout=None,
            data_class=('SYNTHETIC' if profile == 'gw-agent' else None))
        agent = ('agy' if profile == 'agy'
                 else 'gw-agent' if profile == 'gw-agent'
                 else 'claude-developer')
        p1, p2 = self._bind_for(agent)
        with p1, p2:
            if profile == 'agy':
                rc = cli.run_task_agy_delegate(args, store=self.store, route_runner=route)
            elif profile == 'gw-agent':
                rc = cli.run_task_gw_agent_delegate(args, store=self.store, route_runner=route)
            else:
                rc = cli.run_task_claude_delegate(args, store=self.store, route_runner=route)
        self.assertEqual(rc, 1)
        return self.store.get(task['task_id']), route

    def _retry(self, task_id, *, profile, route=None, probe=clean_probe, executor_task=D6):
        route = Route(model=f'{profile}-test-model') if route is None else route
        agent = ('agy' if profile == 'agy'
                 else 'gw-agent' if profile == 'gw-agent'
                 else 'claude-developer')
        p1, p2 = self._bind_for(agent)
        with p1, p2:
            status = cli.run_task_retry_start(
                Namespace(task_id=task_id, executor_task=executor_task, pm_session=PM_SESSION),
                store=self.store, route_runner=route, d6_unchanged=probe)
        return status, route

    def _assert_refused(self, task_id, code, *, profile, probe=clean_probe,
                        executor_task=D6, exc_type=LLMToolError,
                        check_unchanged=True):
        before = self.store.get(task_id)
        route = Route(model=f'{profile}-test-model')
        with self.assertRaises(exc_type) as raised:
            self._retry(task_id, profile=profile, route=route, probe=probe,
                        executor_task=executor_task)
        if exc_type is worker_dispatch.WorkerDispatchDenied:
            self.assertEqual(raised.exception.dispatch_code, code)
        elif getattr(raised.exception, 'code', None) is not None:
            self.assertEqual(raised.exception.code, code)
        else:
            self.assertTrue(str(raised.exception).startswith(code), str(raised.exception))
        self.assertEqual(route.requests, [])
        if check_unchanged:
            self.assertEqual(self.store.get(task_id), before)
        return raised.exception

    def test_retry_start_succeeds_on_agy_and_gw_agent_preserving_route_and_keys(self):
        for profile, worker_key in (('agy', 'agy'), ('gw-agent', 'gw-agent')):
            with self.subTest(profile=profile):
                self.store = GateStore()
                self.evaluate_calls.clear()
                self.quota_calls.clear()
                record, _first = self._start_failed_task(profile)
                failed = record['developer']
                completion = record['completion']
                self.evaluate_calls.clear()
                self.quota_calls.clear()

                status, route = self._retry(record['task_id'], profile=profile)
                self.assertEqual(status, 0)
                self.assertEqual(len(route.requests), 1)
                after = self.store.get(record['task_id'])
                dev = after['developer']
                self.assertEqual(dev['provider_profile'], profile)
                self.assertEqual(dev['state'], 'DEVELOPER_RESPONDED')
                self.assertNotEqual(dev['assignment_id'], failed['assignment_id'])
                self.assertNotEqual(dev['session_id'], failed['session_id'])
                self.assertEqual(after['completion'], completion)
                self.assertEqual(len(after['start_failures']), 1)
                self.assertEqual(after['start_failures'][0]['failed_developer'], failed)
                self.assertEqual(after['start_failures'][0]['retry_assignment_id'],
                                 dev['assignment_id'])
                # Route's own dispatch key, policy_task_id=task_id, and quota gate were used.
                self.assertIn((worker_key, None, record['task_id']), self.evaluate_calls)
                self.assertEqual(self.quota_calls,
                                 [(profile, worker_key, None, record['task_id'])])
                start_audits = [a for a in after['dispatch_audit'] if a['action'] == 'START_RETRY']
                self.assertEqual(len(start_audits), 1)
                self.assertEqual(start_audits[0]['worker_key'], worker_key)
                self.assertEqual(start_audits[0]['decision'], 'ALLOWED')

    def test_refusals_by_fixed_code_for_agy_and_gw_agent(self):
        for profile in ('agy', 'gw-agent'):
            with self.subTest(profile=profile):
                # Dirty D6 -> check 6
                self.store = GateStore()
                record, _ = self._start_failed_task(profile)
                err = self._assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE',
                                           profile=profile, probe=lambda s, write_paths=None: False)
                self.assertIn('check 6', str(err))

                # Raising probe -> check 6
                def boom(s, write_paths=None):
                    raise OSError('probe error')
                err = self._assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE',
                                           profile=profile, probe=boom)
                self.assertIn('check 6', str(err))

                # Different --executor-task -> START_RETRY_D6_CHANGED
                self._assert_refused(record['task_id'], 'START_RETRY_D6_CHANGED',
                                     profile=profile, executor_task='other-d6')

                # Changed PM acceptance -> START_RETRY_CONFLICT
                bad_assign = dict(record['pm_assignment'], acceptance=['Different outcome.'])
                self.store.force(record['task_id'], pm_assignment=bad_assign)
                self._assert_refused(record['task_id'], 'START_RETRY_CONFLICT', profile=profile)
                self.store.force(record['task_id'], pm_assignment=record['pm_assignment'])

                # Paused policy -> OWNER_PAUSED
                worker_key = worker_dispatch.worker_key_for(profile)
                with patch.object(worker_dispatch, 'evaluate',
                                  return_value=_policy_decision(worker_key, False, 'OWNER_PAUSED')):
                    self._assert_refused(record['task_id'], 'OWNER_PAUSED',
                                         profile=profile,
                                         exc_type=worker_dispatch.WorkerDispatchDenied)

                # Quota gate fail -> WORKER_QUOTA_UNAVAILABLE
                with patch.object(cli, '_quota_gate',
                                  return_value=('WORKER_QUOTA_UNAVAILABLE', None)):
                    self._assert_refused(record['task_id'], 'WORKER_QUOTA_UNAVAILABLE',
                                         profile=profile)

                # Post-spawn error code -> check 2
                post_code = ('AGY_TIMEOUT' if profile == 'agy'
                             else 'DEVELOPER_GW_AGENT_TIMEOUT')
                self.store.force(record['task_id'],
                                 developer=dict(record['developer'], error_code=post_code))
                err = self._assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE',
                                           profile=profile)
                self.assertIn('check 2', str(err))

    def test_third_start_failure_refuses_limit_reached_on_agy_and_gw_agent(self):
        for profile, retry_err in (('agy', 'AGY_ENV_INVALID'),
                                   ('gw-agent', 'GW_AGENT_CREDENTIAL_MISSING')):
            with self.subTest(profile=profile):
                self.store = GateStore()
                record, _ = self._start_failed_task(profile)
                for n in (1, 2):
                    status, route = self._retry(
                        record['task_id'], profile=profile,
                        route=Route(error=retry_err, model=f'{profile}-test-model'))
                    self.assertEqual(status, 1)
                    self.assertEqual(len(route.requests), 1)
                    after = self.store.get(record['task_id'])
                    self.assertEqual(len(after['start_failures']), n)
                self._assert_refused(record['task_id'], 'START_RETRY_LIMIT_REACHED',
                                     profile=profile)

    def test_concurrent_write_and_chain_lock_change_refuse_conflict(self):
        for profile in ('agy', 'gw-agent'):
            with self.subTest(profile=profile):
                self.store = GateStore()
                record, _ = self._start_failed_task(profile)
                expected = [None]

                def concurrent(store, task_id):
                    expected[0] = store.force(task_id, updated_at='2026-12-05T09:00:00Z')

                self.store.before_bind = concurrent
                self._assert_refused(record['task_id'], 'START_RETRY_CONFLICT',
                                     profile=profile, check_unchanged=False)
                self.assertEqual(self.store.get(record['task_id']), expected[0])
                self.store.before_bind = None

                replaced = dict(record['developer'], error_code=(
                    'AGY_ENV_INVALID' if profile == 'agy'
                    else 'DEVELOPER_GW_AGENT_CREDENTIAL_MISSING'))

                def gate(args, store, d6_binding, claim):
                    expected[0] = store.force(args.task_id, developer=replaced)
                    return claim()

                with patch.object(cli, '_delegate_chain_gate', side_effect=gate):
                    self._assert_refused(record['task_id'], 'START_RETRY_CONFLICT',
                                         profile=profile, check_unchanged=False)
                self.assertEqual(self.store.get(record['task_id']), expected[0])

    def test_route_specific_first_dispatch_refusals_apply_on_retry(self):
        # AGY: AGY_EXECUTABLE_UNAVAILABLE
        self.store = GateStore()
        agy_rec, _ = self._start_failed_task('agy')
        with patch.object(cli.shutil, 'which', return_value=None):
            self._assert_refused(agy_rec['task_id'], 'AGY_EXECUTABLE_UNAVAILABLE', profile='agy')

        # gw-agent: availability hold and stale gateway
        self.store = GateStore()
        gw_rec, _ = self._start_failed_task('gw-agent')
        with patch.object(cli.worker_availability, 'gw_agent_refusal',
                          return_value='WORKER_GW_AGENT_HELD'):
            self._assert_refused(gw_rec['task_id'], 'WORKER_GW_AGENT_HELD', profile='gw-agent')
        with patch.object(cli, 'installed_gateway_stale', return_value=True):
            self._assert_refused(gw_rec['task_id'], cli.GATEWAY_STALE_CODE, profile='gw-agent')

    def test_repair_packet_persisted_at_first_claim_and_resent_on_retry(self):
        for profile in ('agy', 'gw-agent'):
            with self.subTest(profile=profile):
                self.store = GateStore()
                FakeCallSite.recorded_excerpts = []
                root_id = task_store.new_id()
                packet, base_sha256 = review_packet(root_id)
                record, _first = self._start_failed_task(profile, packet=packet)
                self.assertEqual(record['repair_packet'], start_failure.canonical(packet))
                root = root_record([repair_claim(record['task_id'], packet_sha256=base_sha256)])
                root['task_id'] = root_id
                root['task_binding'] = dict(root['task_binding'], task_id=root_id)
                self.store.add(root)

                status, route = self._retry(record['task_id'], profile=profile)
                self.assertEqual(status, 0)
                self.assertEqual(len(route.requests), 1)
                if profile == 'agy':
                    task_json = route.requests[0]['prompt'].split('\nTASK_JSON=', 1)[1]
                    self.assertIn(record['repair_packet'], task_json)
                else:
                    self.assertEqual(FakeCallSite.recorded_excerpts[-1], REVIEW_PROSE)

                # Tampered repair_packet refuses START_RETRY_REPAIR_PACKET_MISMATCH
                self.store = GateStore()
                bad_packet, _ = review_packet(root_id, version=2, comment_id=7002)
                bad_rec, _ = self._start_failed_task(profile, packet=bad_packet)
                root2 = root_record([repair_claim(bad_rec['task_id'], packet_sha256=base_sha256)])
                root2['task_id'] = root_id
                root2['task_binding'] = dict(root2['task_binding'], task_id=root_id)
                self.store.add(root2)
                self._assert_refused(bad_rec['task_id'], 'START_RETRY_REPAIR_PACKET_MISMATCH',
                                     profile=profile)

    def test_recorded_start_failure_recognises_all_covered_routes_in_repair_cap(self):
        for profile in ('claude', 'agy', 'gw-agent'):
            with self.subTest(profile=profile):
                self.store = GateStore()
                record, _ = self._start_failed_task(profile)
                self.assertTrue(cli._recorded_start_failure(record))
                # A post-spawn failure is NOT a recorded start failure.
                post_code = {'claude': 'CLAUDE_TIMEOUT', 'agy': 'AGY_TIMEOUT',
                             'gw-agent': 'DEVELOPER_GW_AGENT_TIMEOUT'}[profile]
                post = dict(record, developer=dict(record['developer'], error_code=post_code))
                self.assertFalse(cli._recorded_start_failure(post))

        # _check_delegate_repair_cap skips AGY and gw-agent start failures.
        self.store = GateStore()
        agy_rec, _ = self._start_failed_task('agy')
        gw_rec, _ = self._start_failed_task('gw-agent')
        target = self.store.add(task_record(route='agy'))
        with patch.object(self.store, 'completion_d6_task_ids',
                          create=True,
                          return_value=[agy_rec['task_id'], gw_rec['task_id'],
                                        target['task_id']]), \
                patch.object(cli, '_check_repair_limits') as mock_limits:
            args = Namespace(task_id=target['task_id'], executor_task=D6,
                             read_path=list(READ), write_path=[WRITE])
            self._real_check_delegate_repair_cap(
                args, self.store, (_registration('agy'), SNAPSHOT))
            self.assertEqual(mock_limits.call_args.args[5], [])

    def test_opencode_start_retry_is_still_refused(self):
        self.store = GateStore()
        task = self.store.add(task_record(
            route='opencode',
            developer={
                'assignment_id': 'a' * 32, 'selection_source': 'PM',
                'state': 'DEVELOPER_UNAVAILABLE', 'provider_profile': 'opencode',
                'provider_type': None, 'model': None,
                'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
                'session_id': 'dev-opencode-1', 'source_sha': HEAD,
                'source_sha_binding': 'D6_REGISTRY_OBSERVED',
                'read_paths': list(READ), 'write_paths': [WRITE],
                'acceptance': list(ACCEPTANCE), 'egress_basis': EGRESS,
                'artifact': None, 'artifact_sha256': None, 'usage': None,
                'error_code': 'OPENCODE_CONFIG_INVALID', 'execution': None,
                'executor_task_id': D6,
            },
            completion={'state': 'WAITING_EXECUTOR', 'executor_task_id': D6,
                        'evidence': {'source_sha': HEAD, 'result_head': None,
                                     'root': ROOT}},
        ))
        err = self._assert_refused(task['task_id'], 'START_RETRY_NOT_START_FAILURE',
                                   profile='opencode')
        self.assertIn('check 1', str(err))


if __name__ == '__main__':
    unittest.main()
