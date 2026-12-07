"""Tests for #3678: route handoff of review/CI repairs to AGY/OpenCode under I1-I6."""

from argparse import Namespace
import contextlib
from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import llmtool.direct_reassignment as dr
from llmtool.developer_routes.base import RouteResult
from llmtool.errors import LLMToolError
import llmtool.lineage_counts as lineage_counts
import llmtool.opencode_direct_developer as opencode_direct_developer
import llmtool.review_dispatch as review_dispatch
import llmtool.reviewer_families as reviewer_families
import llmtool.start_failure as start_failure
import llmtool.task_completion as task_completion
import llmtool.task_store as task_store
import llmtool.task_submission_cli as cli
import llmtool.worker_availability as worker_availability
import llmtool.worker_dispatch as worker_dispatch


ROOT_ID = '1' * 32
REPAIR_ID = '2' * 32
RUN_ID = '3' * 32
CONTRACT_DIGEST = '4' * 64
D6_TASK = 'd6task-3678'
SOURCE_SHA = 'a' * 40
NEW_HEAD_SHA = 'b' * 40
OLD_ASSIGNMENT = 'c' * 32
ROOT_DIR = '/synthetic/d6-3678'
COMMON_DIR = '/synthetic/common-3678'
BRANCH = 'feature-3678'
READ_PATHS = ['tools/llmtool/llmtool/direct_reassignment.py']
WRITE_PATHS = ['tools/llmtool/llmtool/direct_reassignment.py']
ACCEPTANCE = ['Fix the finding on the D6 head']


@dataclass(frozen=True)
class StubReg:
    task_id: str
    root: str
    common_dir: str
    branch: str
    trusted_agent_id: str
    session_ref: str
    native_session_id: object
    source_sha: str = SOURCE_SHA


@dataclass(frozen=True)
class StubSnapshot:
    head: str = SOURCE_SHA
    clean: bool = True
    root: str = ROOT_DIR
    common_dir: str = COMMON_DIR
    branch: str = BRANCH


class MemoryStore:
    def __init__(self, tasks=None):
        self.tasks = dict(tasks or {})
        self.observations = {}

    def get(self, task_id):
        if task_id not in self.tasks:
            raise KeyError(task_id)
        return json.loads(json.dumps(self.tasks[task_id]))

    def task_ids(self):
        return list(self.tasks)

    def completion_d6_task_ids(self, executor_task):
        return [
            tid for tid, rec in self.tasks.items()
            if (rec.get('completion') or {}).get('executor_task_id') == executor_task
        ]

    @contextlib.contextmanager
    def direct_dispatch_lease(self, task_id):
        yield

    @contextlib.contextmanager
    def chain_lock(self, key):
        yield

    def get_worker_observations(self):
        base = {
            w: {
                'quota': {'status': 'UNKNOWN', 'observed_at': None, 'fresh_until': None,
                          'source': None, 'evidence_sha256': None},
                'runtime': {'status': 'UNKNOWN', 'observed_at': None, 'fresh_until': None,
                            'source': None, 'evidence_sha256': None,
                            'route_failure_count': 0, 'route_paused': False},
            }
            for w in worker_dispatch.WORKERS
        }
        for (w, layer), val in self.observations.items():
            base.setdefault(w, {})[layer] = dict(val)
        return base

    def append_dispatch_audit(self, task_id, entry, *, expected=None):
        rec = self.tasks[task_id]
        rec.setdefault('dispatch_audit', []).append(dict(entry))
        return json.loads(json.dumps(rec))

    def compare_and_update(self, task_id, *, expected=None, **changes):
        rec = self.tasks[task_id]
        if expected:
            for k, v in expected.items():
                if rec.get(k) != v:
                    raise task_store.TaskStoreConflict()
        rec.update(json.loads(json.dumps(changes)))
        return json.loads(json.dumps(rec))

    def reassign_direct_developer(self, task_id, *, current, developer, completion,
                                  verify_binding, pm_reason=None):
        rec = self.tasks[task_id]
        old = current['developer']
        old_evidence = (current.get('completion') or {}).get('evidence') or {}
        entry = {
            'old_assignment': old['assignment_id'],
            'new_assignment': developer['assignment_id'],
            'old_profile': old['provider_profile'],
            'new_profile': developer['provider_profile'],
            'old_session_ref': old_evidence.get('executor_session_ref'),
            'executor_task': completion['executor_task_id'],
            'source_sha': developer['source_sha'],
            'old_record_sha256': current['record_sha256'],
            'reason': ('PENDING' if old['state'] == 'DEVELOPER_PENDING'
                       else 'STOPPED_CONFIRMED' if old.get('dispatch_boundary') == 'STOPPED'
                       else 'FAILED_CONFIRMED' if old['state'] in task_store._DIRECT_REASSIGN_FAILED_STATES
                       else 'NOT_STARTED_CONFIRMED'),
            'recorded_at': '2026-12-07T12:00:00Z',
        }
        if pm_reason is not None:
            entry['pm_reason'] = pm_reason
        replacement = dict(developer, direct_handoffs=[*old.get('direct_handoffs', []), entry])
        assert task_store._valid_direct_handoffs(replacement['direct_handoffs'])
        assert verify_binding() is True
        rec['developer'] = json.loads(json.dumps(replacement))
        rec['completion'] = json.loads(json.dumps(completion))
        decision = worker_dispatch.PolicyDecision(
            worker_dispatch.worker_key_for(developer['provider_profile']),
            True, 'OWNER_POLICY_ALLOWED', '0' * 64)
        rec.setdefault('dispatch_audit', []).append(
            worker_dispatch.audit_entry(
                decision, 'REASSIGN',
                binding=worker_dispatch._assignment_audit_binding(rec, replacement)))
        return json.loads(json.dumps(rec))

    def reconcile_direct_repair_claim(self, root, claim, repair, packet):
        rec = self.tasks[root['task_id']]
        for item in rec['review_repair_claims']:
            if item['repair_task_id'] == repair['task_id']:
                item['state'] = 'DISPATCHED'
        return json.loads(json.dumps(rec))

    def prepare_direct_dispatch(self, task_id, *, expected_developer, developer):
        updated = dict(developer, dispatch_boundary='PREPARED')
        return self.compare_and_update(
            task_id, expected={'developer': expected_developer}, developer=updated)

    def authorize_direct_spawn(self, task_id, *, expected_developer):
        updated = dict(expected_developer, dispatch_boundary='STARTING')
        return self.compare_and_update(
            task_id, expected={'developer': expected_developer}, developer=updated)

    def record_agy_launch(self, task_id, *, assignment_id, pid, start_time, pgid):
        return self.get(task_id)

    def record_opencode_launch(self, task_id, *, assignment_id, pid, start_time, pgid):
        return self.get(task_id)


def _review_packet():
    return {
        'task': ROOT_ID,
        'pr': 42,
        'executor_task': D6_TASK,
        'failed_head': SOURCE_SHA,
        'version': 1,
        'verdict_comment_id': 101,
        'findings_count': 1,
        'reviewer_text_excerpt_untrusted_data': 'Finding: F1 [Medium] fix needed',
    }


def _ci_packet():
    return {
        'task': ROOT_ID,
        'pr': 42,
        'executor_task': D6_TASK,
        'failed_head': SOURCE_SHA,
        'version': 0,
        'verdict_comment_id': 0,
        'findings_count': 0,
        'reviewer_text_excerpt_untrusted_data': (
            f'CI_CHECK_FAILURE check=linux-code run=999 conclusion=failure head={SOURCE_SHA}\n'
            'exit_code=1'
        ),
    }


def _packet_sha(packet, *, ci=False):
    if ci:
        identity = {
            'kind': 'CI', 'task': packet['task'], 'pr': packet['pr'],
            'executor_task': packet['executor_task'], 'head': packet['failed_head'],
            'check_name': 'linux-code', 'check_run_id': 999, 'conclusion': 'failure',
        }
        return hashlib.sha256(start_failure.canonical(identity).encode('utf-8')).hexdigest()
    return hashlib.sha256(start_failure.canonical(packet).encode('utf-8')).hexdigest()


def _make_tasks(*, source_profile='claude', source_state='BLOCKED', source_execution=None,
                source_boundary=None, source_data_class=None, ci=False,
                root_profile='claude', root_model='claude-opus-4-6'):
    packet = _ci_packet() if ci else _review_packet()
    packet_sha = _packet_sha(packet, ci=ci)
    root_agent = 'claude-developer' if root_profile == 'claude' else 'gw-agent'
    source_agent = ('claude-developer' if source_profile == 'claude'
                    else 'gw-agent' if source_profile == 'gw-agent'
                    else dr.AGENTS[source_profile])
    root = {
        'task_id': ROOT_ID,
        'run_id': RUN_ID,
        'schema_version': 2,
        'state': 'PM_RESPONDED',
        'request': 'root task',
        'response': 'root response',
        'task_binding': {'task_id': ROOT_ID, 'run_id': RUN_ID, 'contract_digest': CONTRACT_DIGEST},
        'developer': {
            'provider_profile': root_profile,
            'model': root_model,
            'state': 'DEVELOPER_RESPONDED',
            'source_sha': '0' * 40,
            'created_at': '2026-12-07T10:00:00Z',
            'execution': {'native_session_id': 'sess-root-1', 'cleanup_status': 'CONFIRMED'},
        },
        'completion': {
            'executor_task_id': D6_TASK,
            'evidence': {
                'root': ROOT_DIR, 'common_dir': COMMON_DIR, 'branch': BRANCH,
                'executor_identity': root_agent,
                'executor_session_ref': 'sess-root-ref',
                'executor_native_session_id': 'sess-root-1',
            },
        },
        'review_repair_claims': [{
            'executor_task': D6_TASK,
            'pr': 42,
            'head_sha': SOURCE_SHA,
            'version': 0 if ci else 1,
            'attempt': 1,
            'family': 'pr-42-ec2' if ci else 'pr-42',
            'state': 'UNKNOWN',
            'repair_task_id': REPAIR_ID,
            'comment_id': None if ci else 101,
            'packet_sha256': packet_sha,
            'claimed_at': '2026-12-07T11:00:00Z',
        }],
        'high_debug': [{'task_id': 'debug-3678', 'state': 'RCA_CONFIRMED', 'head_sha': SOURCE_SHA}],
    }
    repair_dev = {
        'assignment_id': OLD_ASSIGNMENT,
        'selection_source': 'PM',
        'provider_profile': source_profile,
        'state': source_state,
        'dispatch_boundary': source_boundary,
        'execution': source_execution,
        'artifact': None,
        'direct_handoffs': [],
        'source_sha': SOURCE_SHA,
        'read_paths': list(READ_PATHS),
        'write_paths': list(WRITE_PATHS),
        'acceptance': list(ACCEPTANCE),
        'egress_basis': 'synthetic egress',
        'data_class': source_data_class,
        'timeout_seconds': 900,
    }
    repair = {
        'task_id': REPAIR_ID,
        'run_id': RUN_ID,
        'schema_version': 2,
        'state': 'PM_RESPONDED',
        'request': 'REPAIR 1/5 of ' + ROOT_ID,
        'response': 'ok',
        'record_sha256': '5' * 64,
        'task_binding': {'task_id': REPAIR_ID, 'run_id': RUN_ID, 'contract_digest': CONTRACT_DIGEST},
        'pm_assignment': {'route': source_profile, 'risk': 'LOW', 'goal': 'fix', 'acceptance': list(ACCEPTANCE)},
        'repair_packet': start_failure.canonical(packet),
        'developer': repair_dev,
        'completion': {
            'executor_task_id': D6_TASK,
            'evidence': {
                'root': ROOT_DIR, 'common_dir': COMMON_DIR, 'branch': BRANCH,
                'executor_identity': source_agent,
                'executor_session_ref': 'sess-root-ref',
                'executor_native_session_id': 'sess-root-1',
            },
        },
        'dispatch_audit': [],
    }
    reg = StubReg(
        task_id=D6_TASK, root=ROOT_DIR, common_dir=COMMON_DIR, branch=BRANCH,
        trusted_agent_id=source_agent, session_ref='sess-root-ref',
        native_session_id='sess-root-1',
    )
    return MemoryStore({ROOT_ID: root, REPAIR_ID: repair}), reg, packet


def _make_args(provider='agy', reassign_reason='claude quota exhausted'):
    return Namespace(
        task_id=REPAIR_ID,
        provider=provider,
        mode='direct' if provider in ('agy', 'claude', 'gw-agent') else 'proposal',
        background=False,
        context_stdin=False,
        reassign_from=OLD_ASSIGNMENT,
        reassign_reason=reassign_reason,
        selection_source='PM',
        executor_task=D6_TASK,
        cwd=ROOT_DIR,
        read_path=list(READ_PATHS),
        write_path=list(WRITE_PATHS),
        acceptance=list(ACCEPTANCE),
        egress_basis='synthetic egress',
        data_class=None,
        owner_ref=None,
        timeout=None,
    )


class RouteHandoffRepair3678Tests(unittest.TestCase):
    def test_claude_and_gw_agent_repair_admitted_to_agy_and_opencode(self):
        cases = [
            ('claude', 'BLOCKED', {'status': 'BLOCKED', 'cleanup_status': 'CONFIRMED', 'native_session_id': None, 'process_exit_code': 1}, None, 'agy'),
            ('claude', 'BLOCKED', {'status': 'BLOCKED', 'cleanup_status': 'CONFIRMED', 'native_session_id': None, 'process_exit_code': 1}, None, 'opencode'),
            ('gw-agent', 'DEVELOPER_UNAVAILABLE', None, 'PUBLIC_REPO', 'agy'),
            ('gw-agent', 'DEVELOPER_OUTPUT_REJECTED', {'status': 'DONE', 'cleanup_status': 'CONFIRMED', 'native_session_id': 'gw-1', 'process_exit_code': 0}, 'PUBLIC_REPO', 'opencode'),
        ]
        for old_prof, old_state, old_exec, data_class, new_prof in cases:
            with self.subTest(old_prof=old_prof, old_state=old_state, new_prof=new_prof):
                store, reg, packet = _make_tasks(
                    source_profile=old_prof, source_state=old_state,
                    source_execution=old_exec, source_data_class=data_class,
                    root_profile=old_prof,
                    root_model='claude-opus-4-6' if old_prof == 'claude' else 'gw',
                )
                root_before = store.get(ROOT_ID)
                counts_before = lineage_counts.lineage_counts(
                    store, root_before, base_family='pr-42', include_successors=True)
                self.assertEqual(counts_before['review_repairs'], 1)
                self.assertEqual(counts_before['review_heads'], {SOURCE_SHA: 'FAIL'})
                self.assertEqual(len(root_before['high_debug']), 1)

                args = _make_args(provider=new_prof, reassign_reason=f'{old_prof} unavailable')
                task = store.get(REPAIR_ID)
                plan = dr.inspect(args, store, task, reg, StubSnapshot(), new_prof, READ_PATHS, WRITE_PATHS)
                self.assertEqual(plan.repair_packet, packet)
                self.assertEqual(plan.pm_reason, f'{old_prof} unavailable')
                self.assertEqual(plan.successor.trusted_agent_id, dr.AGENTS[new_prof])
                self.assertIsNone(plan.successor.native_session_id)
                self.assertTrue(plan.successor.session_ref.startswith('handoff-'))

                new_dev = dict(task['developer'],
                               assignment_id=plan.assignment,
                               provider_profile=new_prof,
                               state='DEVELOPER_PENDING',
                               dispatch_boundary=None,
                               execution=None,
                               timeout_seconds=1800)
                new_comp = dict(task['completion'], evidence=dict(
                    task['completion']['evidence'],
                    executor_identity=plan.successor.trusted_agent_id,
                    executor_session_ref=plan.successor.session_ref,
                    executor_native_session_id=None,
                ))
                with mock.patch.object(dr, '_install_successor'), \
                     mock.patch.object(task_completion, 'bind_executor_task',
                                       side_effect=[(plan.original, plan.snapshot), (plan.successor, plan.snapshot)]):
                    saved = dr.claim(store, plan, new_dev, new_comp)
                handoff = saved['developer']['direct_handoffs'][-1]
                self.assertEqual(handoff['old_profile'], old_prof)
                self.assertEqual(handoff['new_profile'], new_prof)
                self.assertEqual(handoff['reason'], 'FAILED_CONFIRMED')
                self.assertEqual(handoff['pm_reason'], f'{old_prof} unavailable')

                # Successor run completes and produces a new head on the same PR.
                native_sid = 'agy-conv-3678' if new_prof == 'agy' else 'ses_3678'
                exec_status = 'DONE' if new_prof == 'agy' else 'SUCCEEDED'
                responded_dev = dict(saved['developer'],
                                     state='DEVELOPER_RESPONDED',
                                     dispatch_boundary='STARTING',
                                     model='gemini-3-pro' if new_prof == 'agy' else 'opencode-go/model',
                                     artifact='diff --git a/x b/x\n',
                                     artifact_sha256=hashlib.sha256(b'diff --git a/x b/x\n').hexdigest(),
                                     execution={
                                         'status': exec_status,
                                         'process_exit_code': 0,
                                         'cleanup_status': 'CONFIRMED',
                                         'native_session_id': native_sid,
                                     })
                responded_comp = dict(saved['completion'], evidence=dict(
                    saved['completion']['evidence'],
                    executor_native_session_id=native_sid,
                    executor_native_session='VERIFIED',
                    result_head=NEW_HEAD_SHA,
                ))
                binding = worker_dispatch._assignment_audit_binding(saved, responded_dev)
                dispatch_entry = {
                    'attempt_id': 'd' * 32,
                    'worker_key': worker_dispatch.worker_key_for(new_prof),
                    'action': 'DISPATCH',
                    'decision': 'ALLOWED',
                    'reason_code': 'OWNER_POLICY_ALLOWED',
                    'policy_sha256': '0' * 64,
                    'at': '2026-12-07T12:05:00Z',
                    **binding,
                }
                store.compare_and_update(
                    REPAIR_ID,
                    developer=responded_dev,
                    completion=responded_comp,
                    dispatch_audit=[*saved['dispatch_audit'], dispatch_entry],
                )
                successor_reg = replace(plan.successor, native_session_id=native_sid)
                with mock.patch.object(task_completion, 'read_d6_registration', return_value=successor_reg):
                    dr.reconcile_claim(store, REPAIR_ID, OLD_ASSIGNMENT)

                repair_after = store.get(REPAIR_ID)
                root_after = store.get(ROOT_ID)
                counts_after = lineage_counts.lineage_counts(
                    store, root_after, base_family='pr-42', include_successors=True)
                # Same Task ID, lineage, same PR, new result head, and every count preserved.
                self.assertEqual(repair_after['task_id'], REPAIR_ID)
                self.assertIsNone(repair_after.get('continues'))
                self.assertEqual(repair_after['completion']['evidence']['result_head'], NEW_HEAD_SHA)
                self.assertEqual(len(root_after['review_repair_claims']), 1)
                self.assertEqual(root_after['review_repair_claims'][0]['pr'], 42)
                self.assertEqual(root_after['review_repair_claims'][0]['repair_task_id'], REPAIR_ID)
                self.assertEqual(root_after['review_repair_claims'][0]['state'], 'DISPATCHED')
                self.assertEqual(counts_after, counts_before)
                self.assertEqual(len(root_after['high_debug']), len(root_before['high_debug']))
                with mock.patch.object(task_completion, 'read_d6_registration', return_value=successor_reg):
                    admitted = dr.effective_writer_admission(
                        store, root_after, root_after['completion']['evidence'], D6_TASK)
                self.assertEqual(admitted['executor_identity'], dr.AGENTS[new_prof])
                self.assertEqual(admitted['executor_native_session_id'], native_sid)

    def test_ci_repair_admitted_for_handoff(self):
        store, reg, packet = _make_tasks(
            source_profile='claude', source_state='BLOCKED', ci=True)
        args = _make_args(provider='agy', reassign_reason='claude quota out on CI repair')
        with mock.patch.object(start_failure, '_ci_identity_sha256', return_value=_packet_sha(packet, ci=True)):
            plan = dr.inspect(args, store, store.get(REPAIR_ID), reg, StubSnapshot(), 'agy', READ_PATHS, WRITE_PATHS)
        self.assertEqual(plan.repair_packet, packet)
        self.assertEqual(plan.successor.trusted_agent_id, 'agy-developer')

    def test_refuses_run_in_progress_dirty_d6_and_wrong_head(self):
        # 1. Run in progress: DEVELOPER_DISPATCHING without PREPARED
        store, reg, _ = _make_tasks(source_profile='claude', source_state='DEVELOPER_DISPATCHING')
        with self.assertRaises(LLMToolError) as ctx:
            dr.inspect(_make_args(), store, store.get(REPAIR_ID), reg, StubSnapshot(), 'agy', READ_PATHS, WRITE_PATHS)
        self.assertIn('DIRECT_REASSIGN_LAUNCH_UNVERIFIED', str(ctx.exception))

        # 2. Run in progress: execution.status == RUNNING
        store, reg, _ = _make_tasks(source_profile='claude', source_state='BLOCKED',
                                    source_execution={'status': 'RUNNING'})
        with self.assertRaises(LLMToolError) as ctx:
            dr.inspect(_make_args(), store, store.get(REPAIR_ID), reg, StubSnapshot(), 'agy', READ_PATHS, WRITE_PATHS)
        self.assertIn('DIRECT_REASSIGN_LAUNCH_UNVERIFIED', str(ctx.exception))

        # 3. Dirty D6
        store, reg, _ = _make_tasks(source_profile='claude', source_state='BLOCKED')
        with self.assertRaises(LLMToolError) as ctx:
            dr.inspect(_make_args(), store, store.get(REPAIR_ID), reg, StubSnapshot(clean=False), 'agy', READ_PATHS, WRITE_PATHS)
        self.assertIn('DIRECT_REASSIGN_D6_BINDING_MISMATCH', str(ctx.exception))

        # 4. Wrong D6 head (not recorded result head)
        with self.assertRaises(LLMToolError) as ctx:
            dr.inspect(_make_args(), store, store.get(REPAIR_ID), reg, StubSnapshot(head='f' * 40), 'agy', READ_PATHS, WRITE_PATHS)
        self.assertIn('DIRECT_REASSIGN_D6_BINDING_MISMATCH', str(ctx.exception))

    def test_successor_delegate_refuses_paused_route_and_quota_hold_without_mutation(self):
        for provider, worker in (('agy', 'agy'), ('opencode', 'opencode-developer')):
            for layer, expected_code in (
                ('runtime', worker_availability.ROUTE_PAUSE_REFUSAL_CODE),
                ('quota', worker_availability.REFUSAL_CODE),
            ):
                with self.subTest(provider=provider, layer=layer):
                    store, reg, _ = _make_tasks(source_profile='claude', source_state='BLOCKED')
                    before = store.get(REPAIR_ID)
                    if layer == 'runtime':
                        store.observations[(worker, 'runtime')] = {
                            'status': 'FAIL', 'observed_at': '2026-12-07T11:55:00Z',
                            'fresh_until': '2026-12-07T12:25:00Z', 'source': 'LOCAL_OBSERVATION',
                            'evidence_sha256': '0' * 64, 'route_failure_count': 3, 'route_paused': True,
                        }
                    else:
                        store.observations[(worker, 'quota')] = {
                            'status': 'FAIL', 'observed_at': '2026-12-07T11:55:00Z',
                            'fresh_until': '2026-12-07T12:25:00Z', 'source': 'LOCAL_OBSERVATION',
                            'evidence_sha256': '0' * 64,
                        }
                    args = _make_args(provider=provider)
                    allowed = worker_dispatch.PolicyDecision(worker, True, 'OWNER_POLICY_ALLOWED', '0' * 64)
                    with mock.patch.object(cli, '_delegate_d6_binding', return_value=(reg, StubSnapshot())), \
                         mock.patch.object(worker_dispatch, 'evaluate', return_value=allowed), \
                         mock.patch.object(cli, 'load_route_config', return_value={'routes': {'agy': {'executable': 'agy', 'default_model': 'gemini-3-pro', 'default_effort': 'medium', 'max_prompt_bytes': 65536}}}), \
                         mock.patch.object(cli, '_agy_developer_profile', return_value=('gemini-3-pro', 'medium')), \
                         mock.patch.object(cli, '_opencode_developer_profile', return_value=('opencode-go/model', 10)), \
                         mock.patch.object(cli.shutil, 'which', return_value='/usr/bin/true'), \
                         mock.patch.object(cli, '_validate_delegate_workflow_grants'), \
                         mock.patch.object(cli, '_developer_card_prefix') as card_mock:
                        with self.assertRaises(LLMToolError) as ctx:
                            if provider == 'agy':
                                cli.run_task_agy_delegate(args, store=store)
                            else:
                                cli.run_task_opencode_delegate(args, store=store)
                    self.assertEqual(getattr(ctx.exception, 'code', None), expected_code)
                    card_mock.assert_not_called()
                    self.assertEqual(store.get(REPAIR_ID), before)

    def test_old_route_start_failures_not_counted_against_new_route(self):
        store, _reg, _ = _make_tasks(source_profile='agy', source_state='BLOCKED')
        record = store.get(REPAIR_ID)
        failed_claude = {
            'assignment_id': '6' * 32,
            'provider_profile': 'claude',
            'state': 'BLOCKED',
        }
        record['start_failures'] = [
            {
                'failed_developer': {**failed_claude, 'assignment_id': '6' * 32},
                'record_sha256': '7' * 64,
                'retry_assignment_id': '8' * 32,
                'd6_head': SOURCE_SHA,
                'retried_at': '2026-12-07T11:05:00Z',
                'pm_session_id': 'pm-test-3678',
            },
            {
                'failed_developer': {**failed_claude, 'assignment_id': '9' * 32},
                'record_sha256': 'a' * 64,
                'retry_assignment_id': OLD_ASSIGNMENT,
                'd6_head': SOURCE_SHA,
                'retried_at': '2026-12-07T11:10:00Z',
                'pm_session_id': 'pm-test-3678',
            },
        ]
        record['dispatch_audit'] = [
            {
                'attempt_id': 'b' * 32, 'worker_key': 'claude-developer',
                'action': 'START_RETRY', 'decision': 'ALLOWED',
                'reason_code': 'OWNER_POLICY_ALLOWED', 'policy_sha256': '0' * 64,
                'at': '2026-12-07T11:05:00Z',
            },
            {
                'attempt_id': 'c' * 32, 'worker_key': 'claude-developer',
                'action': 'START_RETRY', 'decision': 'ALLOWED',
                'reason_code': 'OWNER_POLICY_ALLOWED', 'policy_sha256': '0' * 64,
                'at': '2026-12-07T11:10:00Z',
            },
        ]
        record['developer']['direct_handoffs'] = [{
            'old_assignment': 'e' * 32, 'new_assignment': OLD_ASSIGNMENT,
            'old_profile': 'claude', 'new_profile': 'agy',
            'old_session_ref': 'sess-root-ref', 'executor_task': D6_TASK,
            'source_sha': SOURCE_SHA, 'old_record_sha256': '5' * 64,
            'reason': 'FAILED_CONFIRMED', 'recorded_at': '2026-12-07T11:20:00Z',
        }]
        self.assertEqual(cli._start_retry_count(record), 0)

    def test_reviewer_excludes_both_old_and_new_author_families(self):
        store, _reg, _ = _make_tasks(
            source_profile='claude', source_state='BLOCKED',
            root_profile='claude', root_model='claude-opus-4-6')
        root = store.tasks[ROOT_ID]
        root['review_repair_claims'][0]['state'] = 'DISPATCHED'
        repair = store.tasks[REPAIR_ID]
        repair['developer'] = {
            'assignment_id': 'f' * 32,
            'provider_profile': 'agy',
            'model': 'gemini-3-pro',
            'state': 'DEVELOPER_RESPONDED',
            'dispatch_boundary': 'STARTING',
            'source_sha': SOURCE_SHA,
            'execution': {
                'status': 'DONE', 'process_exit_code': 0,
                'cleanup_status': 'CONFIRMED', 'native_session_id': 'agy-conv-3678',
            },
            'direct_handoffs': [{
                'old_assignment': OLD_ASSIGNMENT, 'new_assignment': 'f' * 32,
                'old_profile': 'claude', 'new_profile': 'agy',
                'old_session_ref': 'sess-root-ref', 'executor_task': D6_TASK,
                'source_sha': SOURCE_SHA, 'old_record_sha256': '5' * 64,
                'reason': 'FAILED_CONFIRMED', 'recorded_at': '2026-12-07T11:20:00Z',
            }],
        }
        repair['completion']['evidence'].update(
            executor_identity='agy-developer',
            executor_session_ref='handoff-' + ('f' * 32),
            executor_native_session_id='agy-conv-3678',
        )
        binding = worker_dispatch._assignment_audit_binding(repair, repair['developer'])
        repair['dispatch_audit'] = [
            {'attempt_id': '1' * 32, 'worker_key': 'agy', 'action': 'REASSIGN',
             'decision': 'ALLOWED', 'reason_code': 'OWNER_POLICY_ALLOWED',
             'policy_sha256': '0' * 64, 'at': '2026-12-07T11:20:00Z', **binding},
            {'attempt_id': '2' * 32, 'worker_key': 'agy', 'action': 'DISPATCH',
             'decision': 'ALLOWED', 'reason_code': 'OWNER_POLICY_ALLOWED',
             'policy_sha256': '0' * 64, 'at': '2026-12-07T11:21:00Z', **binding},
        ]
        agy_reg = StubReg(
            task_id=D6_TASK, root=ROOT_DIR, common_dir=COMMON_DIR, branch=BRANCH,
            trusted_agent_id='agy-developer', session_ref='handoff-' + ('f' * 32),
            native_session_id='agy-conv-3678',
        )
        with mock.patch.object(task_completion, 'read_d6_registration', return_value=agy_reg):
            families = reviewer_families.head_writer_families(root, store)
            self.assertEqual(families, frozenset({'claude', 'other'}))
            self.assertFalse(reviewer_families.reviewer_allowed_for_families(families, 'claude-reviewer'))
            self.assertFalse(reviewer_families.reviewer_allowed_for_families(families, 'agy-reviewer'))
            self.assertTrue(reviewer_families.reviewer_allowed_for_families(families, 'codex-reviewer'))

            with mock.patch.object(review_dispatch, '_policy',
                                   return_value=worker_dispatch.PolicyDecision('codex-reviewer', True, 'OWNER_POLICY_ALLOWED', '0' * 64)):
                self.assertEqual(review_dispatch._select_reviewer(root, store=store), 'codex-reviewer')
                with self.assertRaises(LLMToolError):
                    review_dispatch._select_reviewer(root, requested='claude-reviewer', store=store)
                with self.assertRaises(LLMToolError):
                    review_dispatch._select_reviewer(root, requested='agy-reviewer', store=store)

    def test_moving_repair_to_claude_or_gw_agent_is_refused(self):
        for target in ('claude', 'gw-agent'):
            with self.subTest(target=target):
                store, reg, _ = _make_tasks(source_profile='agy', source_state='BLOCKED')
                before = store.get(REPAIR_ID)
                args = _make_args(provider=target)
                with self.assertRaises(LLMToolError) as ctx:
                    cli.run_task_delegate(args, store=store)
                self.assertEqual(getattr(ctx.exception, 'code', None), 'DIRECT_REASSIGN_ROUTE_REFUSED')
                with self.assertRaises(LLMToolError) as ctx2:
                    dr.inspect(args, store, store.get(REPAIR_ID), reg, StubSnapshot(), target, READ_PATHS, WRITE_PATHS)
                self.assertIn('DIRECT_REASSIGN_ASSIGNMENT_MISMATCH', str(ctx2.exception))
                self.assertEqual(store.get(REPAIR_ID), before)

    def test_repair_handoff_requires_nonempty_pm_reason(self):
        for bad_reason in (None, '', '   '):
            with self.subTest(reassign_reason=bad_reason):
                store, reg, _ = _make_tasks(source_profile='claude', source_state='BLOCKED')
                before = store.get(REPAIR_ID)
                args = _make_args(provider='agy', reassign_reason=bad_reason)
                with self.assertRaises(LLMToolError) as ctx:
                    dr.inspect(args, store, store.get(REPAIR_ID), reg, StubSnapshot(), 'agy', READ_PATHS, WRITE_PATHS)
                self.assertIn('DIRECT_REASSIGN_REASON_INVALID', str(ctx.exception))
                self.assertEqual(store.get(REPAIR_ID), before)

    def test_successor_uses_own_session_handling_and_timeout(self):
        # Old writer has timeout_seconds=900, session_ref='sess-root-ref', native_session_id='sess-root-1'.
        # AGY successor resolves timeout 1800 and binds its own AGY session; OpenCode resolves 2400 and binds ses_*.
        route_timeouts = {'agy': 1800, 'opencode': 2400}

        # 1. AGY successor
        store, reg, _ = _make_tasks(source_profile='claude', source_state='BLOCKED')
        args = _make_args(provider='agy', reassign_reason='claude quota out')
        allowed_agy = worker_dispatch.PolicyDecision('agy', True, 'OWNER_POLICY_ALLOWED', '0' * 64)
        captured_agy = {}

        def fake_agy_runner(_route, request, *, on_launch, **_kwargs):
            captured_agy['timeout'] = request['timeout']
            on_launch()
            return RouteResult(
                route='agy',
                status='DONE',
                summary='fixed',
                session_id='agy-conv-3678',
                model='gemini-3-pro',
                effort='medium',
                usage=None,
                changed_files=('tools/llmtool/llmtool/direct_reassignment.py',),
                exit_code=0,
                stdout_sha256='0' * 64,
                elapsed_ms=10,
                cleanup_status='CONFIRMED',
                boundary={},
                provider_evidence=None,
                stderr_excerpt=None,
            )

        bind_calls = []

        def fake_bind_executor(task_id, *, expected_common_dir=None, root=None):
            bind_calls.append(task_id)
            if len(bind_calls) == 1:
                return (reg, StubSnapshot())
            rec = store.get(REPAIR_ID)
            handoff = rec['developer']['direct_handoffs'][-1]
            succ = replace(reg, trusted_agent_id='agy-developer',
                           session_ref='handoff-' + handoff['new_assignment'],
                           native_session_id=None)
            return (succ, StubSnapshot())

        def fake_read_d6(task_id, common_dir, **_kwargs):
            rec = store.get(REPAIR_ID)
            handoff = rec['developer']['direct_handoffs'][-1]
            succ = replace(reg, trusted_agent_id='agy-developer',
                           session_ref='handoff-' + handoff['new_assignment'],
                           native_session_id=None)
            if fake_bind_native.called:
                return replace(succ, native_session_id='agy-conv-3678')
            return succ

        fake_bind_native = mock.Mock(return_value='BOUND')
        with mock.patch.object(cli, 'resolve_route_timeout', side_effect=lambda r, _t: route_timeouts[r]), \
             mock.patch.object(cli, '_delegate_d6_binding', return_value=(reg, StubSnapshot())), \
             mock.patch.object(worker_dispatch, 'evaluate', return_value=allowed_agy), \
             mock.patch.object(cli, '_validate_delegate_workflow_grants'), \
             mock.patch.object(cli, 'load_route_config', return_value={'routes': {'agy': {'executable': 'agy', 'default_model': 'gemini-3-pro', 'default_effort': 'medium', 'max_prompt_bytes': 65536, 'max_diff_bytes': 1048576, 'denied_dirs': []}}}), \
             mock.patch.object(cli, '_agy_developer_profile', return_value=('gemini-3-pro', 'medium')), \
             mock.patch.object(cli.shutil, 'which', return_value='/usr/bin/agy'), \
             mock.patch.object(cli, 'resolve_route_max_prompt_bytes', return_value=65536), \
             mock.patch.object(cli, 'resolve_route_max_diff_bytes', return_value=1048576), \
             mock.patch.object(cli, '_developer_card_prefix', return_value=('', '0' * 64)), \
             mock.patch.object(dr, '_install_successor'), \
             mock.patch.object(task_completion, 'bind_executor_task', side_effect=fake_bind_executor), \
             mock.patch.object(task_completion, 'read_d6_registration', side_effect=fake_read_d6), \
             mock.patch.object(task_completion, 'collect_git_snapshot', return_value=StubSnapshot()), \
             mock.patch.object(task_completion, '_worktree_diff', return_value=(['tools/llmtool/llmtool/direct_reassignment.py'], b'diff --git a/x b/x\n')), \
             mock.patch.object(cli, '_record_skill_delivery'), \
             mock.patch.object(cli, '_bind_codex_native_session', fake_bind_native), \
             mock.patch.object(cli, 'run_task_direct_result_event', return_value=0):
            rc = cli.run_task_agy_delegate(args, store=store, route_runner=fake_agy_runner)

        self.assertEqual(rc, 0)
        self.assertEqual(captured_agy['timeout'], 1800)
        saved_agy = store.get(REPAIR_ID)
        self.assertEqual(saved_agy['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(saved_agy['developer']['timeout_seconds'], 1800)
        self.assertEqual(saved_agy['developer']['execution']['native_session_id'], 'agy-conv-3678')
        self.assertEqual(saved_agy['developer']['execution']['usage_source'], 'UNKNOWN')
        self.assertIsNone(saved_agy['developer']['usage'])
        self.assertEqual(saved_agy['completion']['evidence']['executor_native_session_id'], 'agy-conv-3678')
        self.assertTrue(saved_agy['completion']['evidence']['executor_session_ref'].startswith('handoff-'))
        self.assertNotEqual(saved_agy['completion']['evidence']['executor_session_ref'], 'sess-root-ref')

        # 2. OpenCode successor
        store2, reg2, _ = _make_tasks(source_profile='claude', source_state='BLOCKED')
        args2 = _make_args(provider='opencode', reassign_reason='claude quota out')
        allowed_oc = worker_dispatch.PolicyDecision('opencode-developer', True, 'OWNER_POLICY_ALLOWED', '0' * 64)
        captured_oc = {}

        def fake_opencode_run(**kwargs):
            captured_oc['timeout_seconds'] = kwargs['timeout_seconds']
            kwargs['spawn_authorization']()
            return opencode_direct_developer.DirectResult(
                exit_code=0,
                session_id='ses_3678',
                text='fixed',
                usage=None,
                usage_source='UNKNOWN',
                stdout_sha256='0' * 64,
                elapsed_ms=10,
                cleanup_status='CONFIRMED',
                cli_version='opencode v0.0.0',
                source_bytes=128,
                source_file_count=1,
                source_manifest_sha256='1' * 64,
                stderr_excerpt=None,
            )

        bind_calls2 = []

        def fake_bind_executor2(task_id, *, expected_common_dir=None, root=None):
            bind_calls2.append(task_id)
            if len(bind_calls2) == 1:
                return (reg2, StubSnapshot())
            rec = store2.get(REPAIR_ID)
            handoff = rec['developer']['direct_handoffs'][-1]
            succ = replace(reg2, trusted_agent_id='opencode-developer',
                           session_ref='handoff-' + handoff['new_assignment'],
                           native_session_id=None)
            return (succ, StubSnapshot())

        def fake_read_d6_oc(task_id, common_dir, **_kwargs):
            rec = store2.get(REPAIR_ID)
            handoff = rec['developer']['direct_handoffs'][-1]
            succ = replace(reg2, trusted_agent_id='opencode-developer',
                           session_ref='handoff-' + handoff['new_assignment'],
                           native_session_id=None)
            return replace(succ, native_session_id='ses_3678')

        with mock.patch.object(cli, 'resolve_route_timeout', side_effect=lambda r, _t: route_timeouts[r]), \
             mock.patch.object(cli, '_delegate_d6_binding', return_value=(reg2, StubSnapshot())), \
             mock.patch.object(cli, '_validate_delegate_workflow_grants'), \
             mock.patch.object(cli, '_opencode_developer_profile', return_value=('opencode-go/model', 10)), \
             mock.patch.object(cli.shutil, 'which', return_value='/usr/bin/opencode'), \
             mock.patch.object(worker_dispatch, 'evaluate', return_value=allowed_oc), \
             mock.patch.object(cli, '_developer_card_prefix', return_value=('', '0' * 64)), \
             mock.patch.object(dr, '_install_successor'), \
             mock.patch.object(task_completion, 'bind_executor_task', side_effect=fake_bind_executor2), \
             mock.patch.object(cli, '_bootstrap_registered_d6'), \
             mock.patch.object(cli, '_refresh_d6_binding_after_bootstrap', side_effect=lambda r, *_a, **_kw: r), \
             mock.patch.object(opencode_direct_developer, 'run', side_effect=fake_opencode_run), \
             mock.patch.object(cli, '_record_skill_delivery'), \
             mock.patch.object(task_completion, 'collect_git_snapshot', return_value=StubSnapshot()), \
             mock.patch.object(task_completion, '_worktree_diff', return_value=(['tools/llmtool/llmtool/direct_reassignment.py'], b'diff --git a/x b/x\n')), \
             mock.patch.object(cli, '_developer_output_rejection', return_value=None), \
             mock.patch.object(cli, '_revision_sources', return_value={}), \
             mock.patch.object(cli, '_bind_codex_native_session', return_value='BOUND'), \
             mock.patch.object(task_completion, 'read_d6_registration', side_effect=fake_read_d6_oc), \
             mock.patch.object(cli, 'run_task_direct_result_event', return_value=0):
            rc2 = cli.run_task_opencode_delegate(args2, store=store2)

        self.assertEqual(rc2, 0)
        self.assertEqual(captured_oc['timeout_seconds'], 2400)
        saved_oc = store2.get(REPAIR_ID)
        self.assertEqual(saved_oc['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(saved_oc['developer']['timeout_seconds'], 2400)
        self.assertEqual(saved_oc['developer']['execution']['native_session_id'], 'ses_3678')
        self.assertEqual(saved_oc['developer']['execution']['usage_source'], 'UNKNOWN')
        self.assertIsNone(saved_oc['developer']['usage'])
        self.assertEqual(saved_oc['completion']['evidence']['executor_native_session_id'], 'ses_3678')
        self.assertTrue(saved_oc['completion']['evidence']['executor_session_ref'].startswith('handoff-'))
        self.assertNotEqual(saved_oc['completion']['evidence']['executor_session_ref'], 'sess-root-ref')


if __name__ == '__main__':
    unittest.main()
