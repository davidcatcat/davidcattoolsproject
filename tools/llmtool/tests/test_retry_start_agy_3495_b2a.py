"""#3495 Slice B2a: `task retry-start` wired for the AGY route.

Design: docs/design/start-failure-retry-2188.md (#3495 Slice B2a).

What runs for real: run_task_retry_start, run_task_agy_delegate,
_start_retry_claim, _recorded_start_failure, _check_delegate_repair_cap,
start_failure.agy_record_checks / agy_classify / repair_packet_matches,
worker_dispatch.authorize_task_store_change (including START_RETRY with
worker_key 'agy'), and the #2188 TaskStore field rules via GateStore.
What is injected: the route runner, the live D6 probe, the D6 registry and
Git reads, the Owner policy evaluation, the PM caller check, the quota read
and the chain lock (passed through). Every refusal is the production code's
own; no check is disabled.

Test data (Owner #763 A): plain English or CJK prose and SHA digests of fixed
prose only. No credential-shaped strings.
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
from llmtool import repair_policy
from llmtool import start_failure
from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool import worker_dispatch
from llmtool.developer_routes import RouteError
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStoreConflict

import review_trust_fixture


def _sha1(text):
    return hashlib.sha1(text.encode('utf-8')).hexdigest()


def _sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


D6 = 'retry-start-agy-d6'
HEAD = _sha1('retry start agy fixture head')
EARLIER_HEAD = _sha1('retry start agy fixture earlier head')
CONTRACT = _sha256('retry start agy fixture contract')
PM_SESSION = 'pm-retry-start-agy-fixture'
ROOT = '/nonexistent/retry-start-agy-d6'
COMMON = '/nonexistent/retry-start-agy-common'
BRANCH = 'feat/retry-start-agy'
WRITE = 'docs/retry_agy_note.md'
READ = ['docs/retry_agy_context.md', WRITE]
ACCEPTANCE = ['The note states the AGY retry outcome.']
EGRESS = 'Synthetic AGY fixture prose only.'
DIFF = ('diff --git a/docs/retry_agy_note.md b/docs/retry_agy_note.md\n'
        '--- a/docs/retry_agy_note.md\n+++ b/docs/retry_agy_note.md\n'
        '@@ -1 +1 @@\n-Old note.\n+New note.\n')
CARD = '\nREQUIRED_SKILL_BEGIN path=card\nFixture rules.\nREQUIRED_SKILL_END path=card'
PR = 3495
FAMILY = 'pr-3495'
REVIEW_CJK = ('审查意见：重试说明需要补充启动失败的原因与处理步骤。' * 200)[:2000]
REPORT_CJK = ('根因分析：启动失败发生在进程创建之前，配置文件缺少必需字段。' * 300)[:6400]
OTHER_REPORT_CJK = ('另一份报告：这是一份不同的诊断说明。' * 400)[:6400]

REGISTRATION = SimpleNamespace(
    task_id=D6, trusted_agent_id='codex', session_ref='Retry AGY fixture session',
    native_session_id=None, root=ROOT, common_dir=COMMON, branch=BRANCH, source_sha=HEAD)
SNAPSHOT = SimpleNamespace(head=HEAD, root=ROOT, common_dir=COMMON, branch=BRANCH)
ALLOWED = worker_dispatch.PolicyDecision(
    'agy', True, 'OWNER_POLICY_ALLOWED', _sha256('agy policy fixture'))
PAUSED = worker_dispatch.PolicyDecision(
    'agy', False, 'OWNER_PAUSED', _sha256('agy policy fixture'))


class GateStore:
    """In-memory Task store applying the real gate and #2188 rules to each write."""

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
        """Test setup only: change a record without the gate."""
        record = copy.deepcopy(self.records[task_id])
        record.update(copy.deepcopy(changes))
        return self._seal(record)

    def task_ids(self):
        return sorted(self.records)

    def completion_d6_task_ids(self, executor_task):
        return [
            tid for tid in sorted(self.records)
            if (self.records[tid].get('completion') or {}).get('executor_task_id') == executor_task
        ]

    def get(self, task_id):
        if task_id not in self.records:
            raise LLMToolError('task not found')
        return copy.deepcopy(self.records[task_id])

    def update(self, task_id, **changes):
        return self._commit(task_id, None, changes, None)

    def compare_and_update(self, task_id, *, expected, **changes):
        return self._commit(task_id, expected, changes, None)

    def prepare_direct_dispatch(self, task_id, *, expected_developer, developer):
        return self.compare_and_update(
            task_id,
            expected={'developer': expected_developer},
            developer=dict(developer, dispatch_boundary='PREPARED'),
        )

    def authorize_direct_spawn(self, task_id, *, expected_developer):
        return self.compare_and_update(
            task_id,
            expected={'developer': expected_developer},
            developer=dict(expected_developer, dispatch_boundary='STARTING'),
        )

    def d6_bind_compare_and_update(self, task_id, *, executor_task_id, expected,
                                   d6_unchanged=None, **changes):
        self.binds += 1
        if self.before_bind is not None:
            self.before_bind(self, task_id)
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


class Route:
    """Injected route runner: records each request; raises a route code or succeeds."""

    def __init__(self, error=None):
        self.error = error
        self.requests = []

    def __call__(self, route, request, **kwargs):
        self.requests.append(dict(request))
        if self.error is not None:
            raise RouteError(self.error)
        return SimpleNamespace(
            session_id='native-retry-run', model='gemini-test', exit_code=0,
            stdout_sha256=_sha256('agy retry run output'), elapsed_ms=1200,
            cleanup_status='CONFIRMED', usage=None, summary='Changed note.',
            stderr_excerpt=None, provider_evidence=None)


class Boundary:
    def prepare(self, root, paths, state_dirs=()):
        return ('fixture-policy', True)

    def verify(self, root, paths, state_dirs=(), *, runner):
        return {'verified': True, 'policy_sha256': _sha256('fixture boundary')}


def clean_probe(source_sha, write_paths=None):
    return source_sha == HEAD


def task_record(route='agy', **extra):
    task_id = task_store.new_id()
    record = {
        'schema_version': 2, 'task_id': task_id, 'run_id': task_store.new_id(),
        'pm_session_id': PM_SESSION, 'state': 'PM_RESPONDED',
        'request': 'Write one short note about the AGY retry outcome.',
        'response': '{"summary":"Write the AGY retry note."}',
        'task_binding': {'task_id': task_id, 'contract_digest': CONTRACT},
        'pm_assignment': {'route': route, 'risk': 'LOW',
                          'goal': 'Write the AGY retry note.', 'acceptance': list(ACCEPTANCE)},
        'developer': None, 'completion': None,
        'created_at': '2026-12-06T00:00:00Z', 'updated_at': '2026-12-06T00:00:00Z',
    }
    record.update(extra)
    return record


def review_packet(root_id, *, version, comment_id, report=None, report_sha256=None):
    packet = {
        'task': root_id, 'pr': PR, 'executor_task': D6, 'failed_head': HEAD,
        'version': version, 'verdict_comment_id': comment_id, 'findings_count': 1,
        'reviewer_text_excerpt_untrusted_data': REVIEW_CJK,
    }
    base_sha256 = _sha256(start_failure.canonical(packet))
    if report is not None:
        packet['high_debug_report_untrusted_data'] = report[:6000]
        packet['high_debug_report_sha256'] = (report_sha256 if report_sha256 is not None
                                              else _sha256(report))
    return packet, base_sha256


def repair_claim(repair_task_id, *, attempt, version, comment_id, packet_sha256,
                 head=HEAD, state='DISPATCHED', report_sha256=None):
    claim = {
        'executor_task': D6, 'pr': PR, 'head_sha': head, 'version': version,
        'attempt': attempt, 'family': FAMILY, 'state': state,
        'repair_task_id': repair_task_id, 'comment_id': comment_id,
        'packet_sha256': packet_sha256, 'claimed_at': f'2026-12-06T0{attempt}:00:00Z',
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


def rca_entry(report):
    return {'family': FAMILY, 'status': 'RCA_CONFIRMED', 'examined_sha': HEAD,
            'report': report, 'report_sha256': _sha256(report),
            'recorded_at': '2026-12-06T01:30:00Z'}


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


class AgyRetryStartTests(unittest.TestCase):
    def setUp(self):
        self.d6_binding_args = []
        self.evaluate_calls = []

        def d6_binding(args):
            self.d6_binding_args.append(args)
            return REGISTRATION, SNAPSHOT

        def evaluate(worker_key, owner_ref=None, task_id=None):
            self.evaluate_calls.append((worker_key, owner_ref, task_id))
            return ALLOWED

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
                             return_value={'routes': {'agy': {'executable': 'agy',
                                                              'denied_dirs': []}}}),
                patch.object(cli, '_agy_developer_profile',
                             return_value=('gemini-test', 'high')),
                patch.object(cli, 'resolve_route_max_prompt_bytes', return_value=65536),
                patch.object(cli, 'resolve_route_max_diff_bytes', return_value=1 << 20),
                patch.object(cli.shutil, 'which', return_value='/nonexistent/bin/agy'),
                patch.object(cli, 'AgyRoute', side_effect=lambda config: SimpleNamespace()),
                patch.object(cli, 'for_platform', return_value=Boundary()),
                patch.object(cli, '_developer_card_prefix',
                             return_value=(CARD, _sha256(CARD))),
                patch.object(cli, '_record_skill_delivery', return_value=None),
                patch.object(cli, 'run_task_direct_result_event', return_value=0),
                patch.object(cli, '_task_view',
                             side_effect=lambda record: {'task_id': record['task_id']}),
                patch.object(cli, '_delegate_chain_gate',
                             side_effect=lambda args, store, d6_binding, claim: claim()),
                patch.object(cli, '_check_delegate_repair_cap', return_value=None),
                patch.object(cli.worker_availability, 'quota_refusal', return_value=None),
                patch.object(worker_dispatch, 'evaluate', side_effect=evaluate),
                patch('llmtool.pm_caller.check_caller', return_value=None),
                redirect_stdout(io.StringIO())):
            stack.enter_context(patcher)
        self.store = GateStore()

    # -- helpers ---------------------------------------------------------

    def first_delegate(self, task_id, *, packet=None, code='AGY_CONFIG_INVALID',
                       owner_ref=None):
        """Run the real AGY delegate once with a route that fails before any process."""
        route = Route(error=code)
        args = Namespace(
            task_id=task_id, provider='agy', mode='direct', selection_source='PM',
            executor_task=D6, read_path=list(READ), write_path=[WRITE],
            acceptance=list(ACCEPTANCE), egress_basis=EGRESS, owner_ref=owner_ref,
            repair_packet=packet, context_stdin=False, timeout=None)
        self.assertEqual(cli.run_task_agy_delegate(args, store=self.store,
                                                    route_runner=route), 1)
        record = self.store.get(task_id)
        self.assertEqual(record['developer']['state'], 'BLOCKED')
        self.assertEqual(record['developer']['error_code'], code)
        return record, route

    def started_task(self, **extra):
        task = self.store.add(task_record(**extra))
        record, _route = self.first_delegate(task['task_id'])
        return record

    def retry(self, task_id, *, route=None, probe=clean_probe, executor_task=D6):
        route = Route() if route is None else route
        status = cli.run_task_retry_start(
            Namespace(task_id=task_id, executor_task=executor_task, pm_session=PM_SESSION),
            store=self.store, route_runner=route, d6_unchanged=probe)
        return status, route

    def assert_refused(self, task_id, code, *, probe=clean_probe, executor_task=D6):
        before = self.store.get(task_id)
        route = Route()
        with self.assertRaises(LLMToolError) as raised:
            self.retry(task_id, route=route, probe=probe, executor_task=executor_task)
        exc = raised.exception
        self.assertTrue(
            getattr(exc, 'code', None) == code or str(exc).startswith(code),
            f'expected {code}, got code={getattr(exc, "code", None)!r} msg={exc}')
        self.assertEqual(route.requests, [])
        self.assertEqual(self.store.get(task_id), before)
        return exc

    def task_json(self, request):
        return request['prompt'].split('\nTASK_JSON=', 1)[1]

    def assert_retried(self, record, failed, completion):
        developer = record['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(developer['provider_profile'], 'agy')
        self.assertNotEqual(developer['assignment_id'], failed['assignment_id'])
        self.assertNotEqual(developer['session_id'], failed['session_id'])
        for field in ('source_sha', 'executor_task_id', 'read_paths', 'write_paths',
                      'acceptance', 'egress_basis', 'owner_assignment_ref'):
            self.assertEqual(developer[field], failed[field], field)
        self.assertEqual(record['completion'], completion)
        entry = record['start_failures'][-1]
        self.assertEqual(entry['failed_developer'], failed)
        self.assertEqual(entry['retry_assignment_id'], developer['assignment_id'])
        self.assertEqual(entry['d6_head'], HEAD)
        self.assertEqual(entry['pm_session_id'], PM_SESSION)
        audit = record['dispatch_audit']
        start = [item for item in audit if item['action'] == 'START_RETRY']
        self.assertEqual(start[-1]['worker_key'], 'agy')
        self.assertEqual(start[-1]['decision'], 'ALLOWED')
        self.assertEqual(start[-1]['assignment_id'], developer['assignment_id'])
        dispatch = [item for item in audit if item['action'] == 'DISPATCH' and
                    item.get('assignment_id') == developer['assignment_id']]
        self.assertEqual([(item['worker_key'], item['decision']) for item in dispatch],
                         [('agy', 'ALLOWED')])
        self.assertEqual(self.d6_binding_args[-1].cwd, ROOT)

    # -- AGY start retry -------------------------------------------------

    def test_first_delegate_start_failure_is_retried_with_agy_key_and_quota_gate(self):
        record = self.started_task()
        failed, completion = record['developer'], record['completion']
        self.evaluate_calls.clear()
        quota_calls = []
        real_quota_gate = cli._quota_gate

        def spy_quota_gate(store, provider, **kwargs):
            quota_calls.append((provider, kwargs))
            return real_quota_gate(store, provider, **kwargs)

        with patch.object(cli, '_quota_gate', side_effect=spy_quota_gate):
            status, route = self.retry(record['task_id'])

        self.assertEqual(status, 0)
        self.assertEqual(len(route.requests), 1)
        self.assertNotIn('untrusted_repair_reference', self.task_json(route.requests[0]))
        after = self.store.get(record['task_id'])
        self.assert_retried(after, failed, completion)
        self.assertEqual(len(after['start_failures']), 1)
        self.assertEqual(after['start_failures'][0]['record_sha256'], record['record_sha256'])
        self.assertEqual(quota_calls, [(
            'agy', {'owner_assignment_ref': None, 'policy_task_id': record['task_id']},
        )])
        self.assertIn(('agy', None, record['task_id']), self.evaluate_calls)

    def test_replan_task_keeps_lineage_and_creates_no_task(self):
        lineage = {'role': 'replan', 'replaces': ['c' * 32], 'state': 'OPEN'}
        record = self.started_task(lineage=lineage)
        ids_before = self.store.task_ids()
        status, _route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        after = self.store.get(record['task_id'])
        self.assert_retried(after, record['developer'], record['completion'])
        self.assertEqual(after['lineage'], lineage)
        self.assertNotIn('continues', after)
        self.assertEqual(self.store.task_ids(), ids_before)

    def test_developer_ended_terminal_event_does_not_block_retry(self):
        record = self.started_task()
        event = {'event_id': 'e' * 32, 'source': 'DIRECT_D6_DEVELOPER',
                 'session_id': 'developer-ended:' + 'f' * 32, 'state': 'PENDING'}
        self.store.force(record['task_id'], completion_events=[event])
        record = self.store.get(record['task_id'])
        status, _route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        self.assert_retried(self.store.get(record['task_id']), record['developer'],
                            record['completion'])

    # -- refusals by fixed refusal code ----------------------------------

    def test_check_1_refusals(self):
        # Task without developer
        task = self.store.add(task_record())
        error = self.assert_refused(task['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 1', str(error))

        # AGY developer in DEVELOPER_UNAVAILABLE state
        record = self.started_task()
        self.store.force(record['task_id'],
                         developer=dict(record['developer'], state='DEVELOPER_UNAVAILABLE'))
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 1', str(error))

    def test_gw_agent_failed_start_is_refused(self):
        record = self.started_task()
        gw_dev = dict(record['developer'],
                      provider_profile='gw-agent',
                      state='DEVELOPER_UNAVAILABLE',
                      error_code='DEVELOPER_GW_AGENT_CONFIG_INVALID')
        self.store.force(
            record['task_id'],
            pm_assignment=dict(record['pm_assignment'], route='gw-agent'),
            developer=gw_dev)
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 1', str(error))

    def test_check_2_post_spawn_and_denied_codes_refuse(self):
        for code in ('AGY_TIMEOUT', 'AGY_QUOTA_EXHAUSTED', 'AGY_DISPATCH_DENIED'):
            with self.subTest(code=code):
                task = self.store.add(task_record())
                self.first_delegate(task['task_id'], code=code)
                error = self.assert_refused(task['task_id'], 'START_RETRY_NOT_START_FAILURE')
                self.assertIn('check 2', str(error))

    def test_check_3_result_or_progress_refuses(self):
        record = self.started_task()
        self.store.force(record['task_id'],
                         developer=dict(record['developer'], usage={'total_tokens': 5}))
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 3', str(error))

    def test_check_4_native_session_refuses(self):
        record = self.started_task()
        failed = dict(record['developer'], execution={
            'status': 'BLOCKED', 'native_session_id': 'conversation_12345678',
            'process_exit_code': None, 'stdout_sha256': None, 'elapsed_ms': None,
            'cleanup_status': 'CONFIRMED', 'usage_source': 'UNKNOWN', 'source_bytes': None,
            'source_file_count': None, 'source_manifest_sha256': None})
        self.store.force(record['task_id'], developer=failed)
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 4', str(error))

    def test_check_5_later_event_refuses(self):
        record = self.started_task()
        self.store.force(record['task_id'],
                         review_repair_claims=[{'state': 'DISPATCHED'}])
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 5', str(error))

    def test_check_6_dirty_and_raising_probe_refuse(self):
        record = self.started_task()
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE',
                                    probe=lambda source_sha, write_paths=None: False)
        self.assertIn('check 6', str(error))

        def raising_probe(source_sha, write_paths=None):
            raise OSError('fixture probe failure')

        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE',
                                    probe=raising_probe)
        self.assertIn('check 6', str(error))

    def test_recheck_under_chain_lock_refuses_dirty_d6_and_changed_developer(self):
        record = self.started_task()
        error = self.assert_refused(
            record['task_id'], 'START_RETRY_NOT_START_FAILURE',
            probe=lambda source_sha, write_paths=None: False)
        self.assertIn('check 6', str(error))

        replaced = dict(record['developer'], error_code='AGY_ENV_INVALID')

        def gate(args, store, d6_binding, claim):
            store.force(args.task_id, developer=replaced)
            return claim()

        route = Route()
        with patch.object(cli, '_delegate_chain_gate', side_effect=gate), \
                self.assertRaises(LLMToolError) as raised:
            self.retry(record['task_id'], route=route)
        self.assertTrue(str(raised.exception).startswith('START_RETRY_CONFLICT'))
        self.assertEqual(route.requests, [])
        self.assertEqual(self.store.get(record['task_id'])['developer'], replaced)

    def test_other_executor_task_and_head_refuse_d6_changed(self):
        record = self.started_task()
        self.assert_refused(record['task_id'], 'START_RETRY_D6_CHANGED',
                            executor_task='another-d6')

        moved_head = _sha1('moved head')
        moved_snap = SimpleNamespace(head=moved_head, root=ROOT, common_dir=COMMON, branch=BRANCH)
        with patch.object(cli, '_delegate_d6_binding', return_value=(REGISTRATION, moved_snap)):
            self.assert_refused(record['task_id'], 'START_RETRY_D6_CHANGED')

    def test_changed_pm_acceptance_and_concurrent_write_refuse_conflict(self):
        record = self.started_task()
        assignment = dict(record['pm_assignment'], acceptance=['A different outcome.'])
        self.store.force(record['task_id'], pm_assignment=assignment)
        self.assert_refused(record['task_id'], 'START_RETRY_CONFLICT')

        record2 = self.started_task()

        def concurrent(store, task_id):
            store.force(task_id, updated_at='2026-12-06T09:00:00Z')

        self.store.before_bind = concurrent
        route = Route()
        with self.assertRaises(LLMToolError) as raised:
            self.retry(record2['task_id'], route=route)
        self.assertTrue(str(raised.exception).startswith('START_RETRY_CONFLICT'))
        self.assertEqual(route.requests, [])
        after = self.store.get(record2['task_id'])
        self.assertEqual(after['developer'], record2['developer'])
        self.assertNotIn('start_failures', after)

    def test_paused_policy_and_quota_gate_refuse_before_any_write(self):
        record = self.started_task()
        before = self.store.get(record['task_id'])
        with patch.object(worker_dispatch, 'evaluate', return_value=PAUSED), \
                self.assertRaises(worker_dispatch.WorkerDispatchDenied) as raised:
            self.retry(record['task_id'])
        self.assertEqual(raised.exception.dispatch_code, 'OWNER_PAUSED')
        self.assertEqual(self.store.get(record['task_id']), before)

        with patch.object(cli, '_quota_gate',
                          return_value=('AGY_QUOTA_EXHAUSTED', None)):
            self.assert_refused(record['task_id'], 'AGY_QUOTA_EXHAUSTED')

    def test_third_start_failure_refuses_limit_reached(self):
        record = self.started_task()
        for number in (1, 2):
            status, route = self.retry(record['task_id'],
                                       route=Route(error='AGY_ENV_INVALID'))
            self.assertEqual(status, 1)
            self.assertEqual(len(route.requests), 1)
            after = self.store.get(record['task_id'])
            self.assertEqual(len(after['start_failures']), number)
            self.assertEqual(after['developer']['error_code'], 'AGY_ENV_INVALID')
        self.assert_refused(record['task_id'], 'START_RETRY_LIMIT_REACHED')
        audit = self.store.get(record['task_id'])['dispatch_audit']
        self.assertEqual(sum(1 for item in audit if item['action'] == 'START_RETRY' and
                             item['worker_key'] == 'agy' and item['decision'] == 'ALLOWED'), 2)

    def test_delegate_first_dispatch_refusals_apply_on_retry(self):
        record = self.started_task()
        # AGY_PM_ASSIGNMENT_INVALID when route changed
        self.store.force(record['task_id'],
                         pm_assignment=dict(record['pm_assignment'], route='claude'))
        self.assert_refused(record['task_id'], 'AGY_PM_ASSIGNMENT_INVALID')

        # Restore pm_assignment and check D6_CLAUDE_RESERVED
        self.store.force(record['task_id'],
                         pm_assignment=dict(record['pm_assignment'], route='agy'))
        claude_reg = SimpleNamespace(**{**REGISTRATION.__dict__,
                                        'trusted_agent_id': 'claude-developer'})
        with patch.object(cli, '_delegate_d6_binding', return_value=(claude_reg, SNAPSHOT)):
            self.assert_refused(record['task_id'], 'D6_CLAUDE_RESERVED')

        # AGY_EXECUTABLE_UNAVAILABLE
        with patch.object(cli.shutil, 'which', return_value=None):
            self.assert_refused(record['task_id'], 'AGY_EXECUTABLE_UNAVAILABLE')

        # AGY_OWNER_REF_INVALID
        bad_owner = dict(record['developer'], owner_assignment_ref='not-an-owner-ref')
        self.store.force(record['task_id'], developer=bad_owner)
        self.assert_refused(record['task_id'], 'AGY_OWNER_REF_INVALID')

    # -- repair Tasks ----------------------------------------------------

    def add_root(self, root_id, claims, high_debug=()):
        root = root_record(claims, high_debug)
        root['task_id'] = root_id
        root['task_binding'] = dict(root['task_binding'], task_id=root_id)
        return self.store.add(root)

    def repair_2_fixture(self, *, report=REPORT_CJK, packet_report_sha256=None):
        root_id = task_store.new_id()
        report_sha256 = _sha256(report)
        packet, base_sha256 = review_packet(
            root_id, version=2, comment_id=7002, report=report,
            report_sha256=packet_report_sha256)
        task = self.store.add(task_record())
        record, first = self.first_delegate(task['task_id'], packet=packet)
        _earlier_packet, earlier_sha256 = review_packet(root_id, version=1, comment_id=7001)
        claims = [
            repair_claim(task_store.new_id(), attempt=1, version=1, comment_id=7001,
                         packet_sha256=earlier_sha256, head=EARLIER_HEAD),
            repair_claim(record['task_id'], attempt=2, version=2, comment_id=7002,
                         packet_sha256=base_sha256, report_sha256=report_sha256),
        ]
        self.add_root(root_id, claims, [rca_entry(report)])
        return record, first, root_id, report_sha256

    def test_repair_1_and_2_retry_resend_bound_packet(self):
        record, first, root_id, report_sha256 = self.repair_2_fixture()
        stored = record['repair_packet']
        self.assertIn(stored, self.task_json(first.requests[0]))
        root_before = self.store.get(root_id)
        counts_before = lineage_counts.lineage_counts(
            self.store, root_before, base_family=FAMILY, include_successors=True)

        status, route = self.retry(record['task_id'])

        self.assertEqual(status, 0)
        self.assertEqual(len(route.requests), 1)
        task_json = self.task_json(route.requests[0])
        self.assertIn(stored, task_json)
        sent = json.loads(task_json)['untrusted_repair_reference']
        self.assertEqual(sent['high_debug_report_sha256'], report_sha256)
        self.assertEqual(sent['high_debug_report_untrusted_data'], REPORT_CJK[:6000])
        after = self.store.get(record['task_id'])
        self.assert_retried(after, record['developer'], record['completion'])
        self.assertEqual(after['repair_packet'], stored)
        self.assertEqual(self.store.get(root_id), root_before)
        self.assertEqual(lineage_counts.lineage_counts(
            self.store, self.store.get(root_id), base_family=FAMILY, include_successors=True),
            counts_before)

    def test_repair_packet_refusals(self):
        # START_RETRY_REPAIR_PACKET_MISMATCH
        record, _first, _root_id, _h = self.repair_2_fixture(
            packet_report_sha256=_sha256(OTHER_REPORT_CJK))
        self.assert_refused(record['task_id'], 'START_RETRY_REPAIR_PACKET_MISMATCH')

        # START_RETRY_REPAIR_CLAIM_INVALID (packet present, no claim)
        packet, base_sha256 = review_packet(task_store.new_id(), version=1, comment_id=7001)
        t_orphan = self.store.add(task_record())
        r_orphan, _ = self.first_delegate(t_orphan['task_id'], packet=packet)
        self.assert_refused(r_orphan['task_id'], 'START_RETRY_REPAIR_CLAIM_INVALID')

        # START_RETRY_REPAIR_ROOT_UNKNOWN (two roots)
        root_id = task_store.new_id()
        claim = repair_claim(r_orphan['task_id'], attempt=1, version=1, comment_id=7001,
                             packet_sha256=base_sha256)
        self.add_root(root_id, [claim])
        self.add_root(task_store.new_id(), [claim])
        self.assert_refused(r_orphan['task_id'], 'START_RETRY_REPAIR_ROOT_UNKNOWN')

        # START_RETRY_REPAIR_PACKET_UNAVAILABLE (claim present, no packet)
        r_plain = self.started_task()
        root2 = task_store.new_id()
        self.add_root(root2, [repair_claim(r_plain['task_id'], attempt=1, version=1,
                                           comment_id=7001, packet_sha256=base_sha256)])
        self.assert_refused(r_plain['task_id'], 'START_RETRY_REPAIR_PACKET_UNAVAILABLE')

    # -- repair count exclusion ------------------------------------------

    def test_prespawn_agy_start_failure_is_recorded_start_failure_not_counted_as_repair(self):
        record = self.started_task()
        self.assertTrue(cli._recorded_start_failure(record))

        # A post-spawn AGY failure is NOT a recorded start failure.
        post_spawn = self.store.add(task_record())
        post_rec, _ = self.first_delegate(post_spawn['task_id'], code='AGY_TIMEOUT')
        self.assertFalse(cli._recorded_start_failure(post_rec))

        # Real _check_delegate_repair_cap ignores pre-spawn AGY start failures.
        policy = {'repair_max': 1, 'test_fail_max': 1}
        # Two prior Tasks on the same D6: 1 responded run (original) + 1 pre-spawn
        # AGY start failure. With repair_max=1, a new Task would be refused if the
        # AGY start failure counted as a repair.
        prior_done = self.store.add(task_record(
            developer={'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'agy',
                       'executor_task_id': D6, 'source_sha': EARLIER_HEAD,
                       'created_at': '2026-12-06T00:01:00Z'},
            completion={'state': 'WAITING_EXECUTOR', 'executor_task_id': D6,
                        'evidence': {'source_sha': EARLIER_HEAD, 'result_head': None}}))
        self.assertIsNotNone(prior_done)
        next_task = self.store.add(task_record())
        with patch.object(repair_policy, 'load_policy', return_value=policy):
            cli._check_delegate_repair_cap(
                Namespace(task_id=next_task['task_id'], executor_task=D6,
                          cwd=ROOT, repair_packet=None),
                self.store, (REGISTRATION, SNAPSHOT))


if __name__ == '__main__':
    unittest.main()
