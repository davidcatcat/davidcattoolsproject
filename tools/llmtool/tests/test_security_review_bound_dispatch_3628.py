"""Tests for #3628: bound security review dispatch, result recording, and repair."""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import (review_dispatch, review_repair, review_result,
                     task_advance)
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore

import review_trust_fixture


TASK = 'a' * 32
RUN = 'b' * 32
HEAD = 'c' * 40
CONTRACT = 'd' * 64
EXECUTOR = 'executor-d6'
PR = 42


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _security_verdict_text(status='PASS', *, version=91, head=HEAD,
                           task_id=TASK, run_id=RUN, contract=CONTRACT,
                           findings=None):
    marker_status = 'PASS' if status == 'PASS' else 'FIX'
    lines = [
        f'<!-- activity: type=security_review_verdict actor=Codex target=PM status={marker_status} -->',
        f'Verdict: {status} | Version: v{version} | HEAD: {head}',
    ]
    if status == 'PASS':
        lines.append('SECURITY ACCEPT')
    else:
        for finding in (findings or ['Finding: F1 [High] tools/app.py:12 Fix input validation']):
            lines.append(finding)
    lines.append(
        f'LLMTOOL-SECURITY-REVIEW-BINDING v1 task={task_id} run={run_id} '
        f'contract={contract} head={head}'
    )
    return '\n'.join(lines) + '\n'


def _formal_verdict_text(status='PASS', *, version=1, head=HEAD,
                         task_id=TASK, run_id=RUN, contract=CONTRACT):
    marker_status = 'PASS' if status == 'PASS' else 'FIX'
    lines = [
        f'<!-- activity: type=review_verdict actor=Codex target=PM status={marker_status} -->',
        f'Verdict: {status} | Version: v{version} | HEAD: {head}',
    ]
    if status == 'PASS':
        lines.append('FORMAL SECURITY/FUNCTIONAL/QA ACCEPT')
    else:
        lines.append('Finding: F1 [High] tools/app.py:12 Fix formal issue')
    lines.append(
        f'LLMTOOL-REVIEW-BINDING v1 task={task_id} run={run_id} '
        f'contract={contract} head={head}'
    )
    return '\n'.join(lines) + '\n'


def _codex_jsonl(review_text, *, verdict='PASS', thread_id='thread-sec-1',
                 task_id=TASK, run_id=RUN, head=HEAD):
    payload = json.dumps({
        'task_id': task_id,
        'run_id': run_id,
        'head': head,
        'verdict': verdict,
        'review': review_text,
    })
    events = [
        json.dumps({'type': 'thread.started', 'thread_id': thread_id}),
        json.dumps({'type': 'item.completed',
                    'item': {'type': 'agent_message', 'text': payload}}),
    ]
    return ('\n'.join(events) + '\n').encode('utf-8')


def _create_task(store, *, task_id=TASK, run_id=RUN, head=HEAD,
                 contract=CONTRACT, provider_profile='claude',
                 task_kind='ROOT', parent_task_id=None,
                 lineage_root_id=None, lineage_depth=0):
    extra = {}
    if task_kind != 'ROOT':
        extra['task_kind'] = task_kind
        extra['parent_task_id'] = parent_task_id
        extra['lineage_root_id'] = lineage_root_id or parent_task_id
        extra['lineage_depth'] = lineage_depth
        if task_kind == 'CHILD':
            extra['split_index'] = 1
    store.create(
        task_id=task_id,
        run_id=run_id,
        pm_session_id='pm-session',
        goal='Verify security review binding',
        acceptance=['Security review binds cleanly'],
        task_binding={
            'task_id': task_id,
            'run_id': run_id,
            'contract_digest': contract,
        },
        developer={
            'provider_profile': provider_profile,
            'read_paths': ['tools/app.py'],
            'write_paths': ['tools/app.py'],
            'base_head': '0' * 40,
        },
        **extra,
    )
    rec = store.get(task_id)
    store.compare_and_update(
        task_id,
        expected={'record_sha256': rec['record_sha256']},
        completion={
            'executor_task_id': EXECUTOR,
            'evidence': {
                'common_dir': '/repo/.git',
                'result': {'head_sha': head},
            },
        },
    )
    return store.get(task_id)


def _seed_completed_claim(store, *, task_id=TASK, kind='security', status='PASS',
                          version=91, verdict_text=None):
    rec = store.get(task_id)
    if verdict_text is None:
        verdict_text = (
            _security_verdict_text(status, version=version, task_id=task_id)
            if kind == 'security'
            else _formal_verdict_text(status, version=version, task_id=task_id)
        )
    claim = {
        'executor_task': EXECUTOR,
        'pr': PR,
        'head_sha': HEAD,
        'version': version,
        'state': 'CLAIMED',
        'reviewer_task': f'reviewer-{kind}-{version}',
        'native_session_id': None,
        'account_mode': 'CODEX_CLI',
        'claimed_at': '2026-10-27T00:00:00Z',
        'updated_at': '2026-10-27T00:00:00Z',
        'rules_sha256': 'f' * 64,
        'review_kind': kind,
    }
    store.compare_and_update(
        task_id, expected={'record_sha256': rec['record_sha256']},
        review_dispatch_claim=[claim])
    rec = store.get(task_id)
    completed = dict(
        claim,
        state='COMPLETED',
        native_session_id=f'thread-{kind}-{version}',
        updated_at='2026-10-27T00:01:00Z',
        review_result={
            'task_id': task_id,
            'run_id': RUN,
            'contract_digest': CONTRACT,
            'head': HEAD,
            'verdict': status,
            'review_text': verdict_text,
        },
    )
    store.compare_and_update(
        task_id, expected={'record_sha256': rec['record_sha256']},
        review_dispatch_claim=[completed])
    return completed


class SecurityReviewDispatchTests(unittest.TestCase):
    """Acceptance 1 & 5: bound security dispatch for versions 91..9999."""

    def test_dispatch_security_review_records_bound_completed_claim_and_replays(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(Path(tmp))
            _create_task(store)
            executor = SimpleNamespace(
                result_sha=HEAD, root='/repo/worktree',
                common_dir='/repo/.git', branch='task-branch')
            reviewer_d6 = SimpleNamespace(
                result_sha=HEAD, root='/repo/reviewer-wt',
                common_dir='/repo/.git', branch='reviewer-branch')
            gate = SimpleNamespace(allowed=True, reason_code='ALLOWED')
            role = {'source': 'roles', 'provider': 'codex', 'model': 'gpt-6.1-sol',
                    'effort': 'high', 'config_dir': None, 'account': 'codex-1'}

            for version in (91, 9999):
                with self.subTest(version=version):
                    verdict_text = _security_verdict_text('PASS', version=version)
                    raw_stream = _codex_jsonl(
                        verdict_text, verdict='PASS',
                        thread_id=f'thread-sec-{version}')
                    proc_result = SimpleNamespace(
                        returncode=0, stdout=raw_stream, stderr=b'')
                    with patch.object(review_dispatch.task_completion, 'validate_task_binding'), \
                            patch.object(review_dispatch.task_completion, 'read_d6_registration',
                                         side_effect=[executor, executor, reviewer_d6]), \
                            patch.object(review_dispatch.task_completion, 'collect_git_snapshot',
                                         return_value=SimpleNamespace(
                                             head=HEAD, root='/repo/worktree',
                                             common_dir='/repo/.git', branch='task-branch',
                                             clean=True)), \
                            patch.object(review_dispatch.task_completion, '_github_get',
                                         return_value={'number': PR, 'head': {'sha': HEAD},
                                                       'base': {'sha': '0' * 40}}), \
                            patch.object(review_dispatch, '_policy', return_value=gate), \
                            patch.object(review_dispatch.worker_dispatch, 'evaluate',
                                         return_value=gate), \
                            patch.object(review_dispatch, '_resolve_reviewer_role',
                                         return_value=role), \
                            patch.object(review_dispatch, '_review_rules',
                                         return_value=('RULES\n', 'f' * 64)), \
                            patch.object(review_dispatch, '_resolve_github_login',
                                         return_value='ddavidccatssun'), \
                            patch.object(review_dispatch.developer_routes, 'role_timeout',
                                         return_value=60), \
                            patch.object(review_dispatch.shutil, 'which',
                                         return_value='/usr/local/bin/codex'), \
                            patch.object(review_dispatch.subprocess, 'run',
                                         return_value=proc_result):
                        out = review_dispatch.dispatch_review(
                            store=store, task_id=TASK, executor_task=EXECUTOR,
                            pr_number=PR, version=version, kind='security',
                            create_d6=lambda **_kw: None,
                            bind_session=lambda **_kw: None,
                            prompt_renderer=lambda *args: f'PROMPT v{args[4]}')
                    self.assertEqual(out['verdict'], 'PASS')
                    claims = store.get(TASK)['review_dispatch_claim']
                    claim = claims[-1]
                    self.assertEqual(claim['state'], 'COMPLETED')
                    self.assertEqual(claim['review_kind'], 'security')
                    self.assertEqual(claim['version'], version)
                    self.assertEqual(claim['head_sha'], HEAD)
                    self.assertEqual(claim['rules_sha256'], 'f' * 64)
                    self.assertEqual(claim['review_result']['task_id'], TASK)
                    self.assertEqual(claim['review_result']['run_id'], RUN)
                    self.assertEqual(claim['review_result']['contract_digest'], CONTRACT)
                    self.assertEqual(claim['review_result']['head'], HEAD)
                    self.assertEqual(claim['review_result']['verdict'], 'PASS')
                    self.assertEqual(claim['review_result']['review_text'], verdict_text)

            # Replaying v91 on the same head returns the existing COMPLETED claim.
            with patch.object(review_dispatch, '_preflight',
                              return_value=(TASK, executor, HEAD, '0' * 40, 'codex-reviewer')), \
                    patch.object(review_dispatch.worker_dispatch, 'evaluate',
                                 return_value=gate):
                replay = review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=91, kind='security')
            self.assertEqual(replay['version'], 91)
            self.assertEqual(replay['verdict'], 'PASS')

    def test_dispatch_security_review_enforces_codex_only_and_cross_family(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(Path(tmp))
            _create_task(store, provider_profile='claude')
            executor = SimpleNamespace(
                result_sha=HEAD, root='/repo/worktree',
                common_dir='/repo/.git', branch='task-branch')
            gate = SimpleNamespace(allowed=True, reason_code='ALLOWED')

            with patch.object(review_dispatch.task_completion, 'validate_task_binding'), \
                    patch.object(review_dispatch.task_completion, 'read_d6_registration',
                                 return_value=executor), \
                    patch.object(review_dispatch.task_completion, 'collect_git_snapshot',
                                 return_value=SimpleNamespace(
                                     head=HEAD, root='/repo/worktree',
                                     common_dir='/repo/.git', branch='task-branch',
                                     clean=True)), \
                    patch.object(review_dispatch, '_policy', return_value=gate), \
                    self.assertRaises(LLMToolError) as caught:
                review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=91, kind='security',
                    reviewer='claude-reviewer')
            self.assertEqual(caught.exception.review_dispatch_code, 'REVIEWER_INVALID')

            # Codex-authored Task cannot be security-reviewed by codex-reviewer.
            codex_task_id = '1' * 32
            _create_task(store, task_id=codex_task_id, provider_profile='codex')
            with patch.object(review_dispatch, '_policy', return_value=gate), \
                    self.assertRaises(LLMToolError) as caught:
                review_dispatch.dispatch_review(
                    store=store, task_id=codex_task_id, executor_task=EXECUTOR,
                    pr_number=PR, version=91, kind='security')
            self.assertEqual(caught.exception.review_dispatch_code, 'REVIEWER_SAME_FAMILY')


class SecurityReviewResultTests(unittest.TestCase):
    """Acceptance 2: record_review_result binds security claims and never calls github_get."""

    def test_record_security_pass_and_fail_without_github_get(self):
        def forbid_github(_path):
            raise AssertionError('github_get must not be called for kind=security')

        for status, expected_state in (('PASS', 'REVIEW_PASS'), ('FAIL', 'REVIEW_FAIL')):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                store = TaskStore(Path(tmp))
                _create_task(store)
                _seed_completed_claim(store, kind='security', status=status, version=91)
                res = review_result.record_review_result(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=91, kind='security',
                    github_get=forbid_github)
                self.assertEqual(res['state'], expected_state)
                events = store.get(TASK)['completion_events']
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]['review_kind'], 'security')
                self.assertTrue(events[0]['session_id'].startswith('secreview-'))

    def test_record_security_rejects_unbound_mismatched_and_forged(self):
        def forbid_github(_path):
            raise AssertionError('github_get must not be called for kind=security')

        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(Path(tmp))
            _create_task(store)
            # 1. Missing claim
            with self.assertRaises(LLMToolError) as caught:
                review_result.record_review_result(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=91, kind='security',
                    github_get=forbid_github)
            self.assertEqual(caught.exception.review_dispatch_code,
                             'REVIEW_RESULT_CLAIM_MISSING')

            # 2. Mismatched kind (security claim recorded as formal)
            _seed_completed_claim(store, kind='security', status='PASS', version=91)
            with self.assertRaises(LLMToolError) as caught:
                review_result.record_review_result(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=91, kind='formal',
                    github_get=forbid_github)
            self.assertEqual(caught.exception.review_dispatch_code,
                             'REVIEW_RESULT_CLAIM_INVALID')

        # 3. Forged / malformed security verdict text (missing SECURITY ACCEPT)
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(Path(tmp))
            _create_task(store)
            forged = _security_verdict_text('PASS', version=91).replace(
                'SECURITY ACCEPT\n', 'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n')
            _seed_completed_claim(store, kind='security', status='PASS', version=91,
                                  verdict_text=forged)
            with self.assertRaises(LLMToolError) as caught:
                review_result.record_review_result(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=91, kind='security',
                    github_get=forbid_github)
            self.assertEqual(caught.exception.review_dispatch_code,
                             'REVIEW_RESULT_INVALID')


class SecurityReviewRepairAndGateTests(unittest.TestCase):
    """Acceptance 3 & 4: repair_review on ROOT/CHILD/REPLAN, cap count, and gate separation."""

    def _run_security_repair(self, store, *, task_id=TASK, version=91, repair_max=5):
        _seed_completed_claim(store, task_id=task_id, kind='security',
                              status='FAIL', version=version)
        review_result.record_review_result(
            store=store, task_id=task_id, executor_task=EXECUTOR,
            pr_number=PR, version=version, kind='security',
            github_get=lambda _p: (_ for _ in ()).throw(AssertionError('no github')))

        policy = SimpleNamespace(
            repair_max=repair_max, test_fail_max=5, debug_after_fail=3,
            debug_max=3, split_max_children=3, replan_max=1,
            route_failure_pause_after=3,
        )
        gate = SimpleNamespace(allowed=True, reason_code='ALLOWED')
        recorded_tasks = []

        def fake_recorder(*, store, task_id, repair_task_id, **kwargs):
            recorded_tasks.append((repair_task_id, kwargs))
            return {'task_id': repair_task_id}

        with patch.object(review_repair.worker_dispatch, 'evaluate', return_value=gate), \
                patch.object(review_repair.worker_availability, 'route_pause_code',
                             return_value=None), \
                patch.object(review_repair.worker_availability, 'fresh_quota_fail',
                             return_value=False), \
                patch.object(review_repair, '_current_d6_head', return_value=HEAD), \
                patch.object(review_repair, '_read_scope_gate'), \
                patch.object(review_repair, '_policy', return_value=policy), \
                patch.object(review_repair, '_write_repair_packet',
                             return_value='/tmp/sec-repair-packet.json'), \
                patch.object(review_repair.shutil, 'which',
                             return_value='/usr/local/bin/claude'):
            out = review_repair.repair_review(
                store=store, task_id=task_id, executor_task=EXECUTOR,
                pr_number=PR, current_head=HEAD,
                github_get=lambda _p: (_ for _ in ()).throw(AssertionError('no github')),
                repair_task_recorder=fake_recorder,
                delegate_callable=lambda **_kw: {'status': 'DISPATCHED'},
            )
        return out, recorded_tasks

    def test_repair_review_accepts_security_fail_on_root_child_and_replan(self):
        root_id = 'a' * 32
        child_id = '1' * 32
        replan_id = '2' * 32
        for kind, tid, parent in (('ROOT', root_id, None),
                                  ('CHILD', child_id, root_id),
                                  ('REPLAN', replan_id, root_id)):
            with self.subTest(task_kind=kind), tempfile.TemporaryDirectory() as tmp:
                store = TaskStore(Path(tmp))
                if parent is not None:
                    _create_task(store, task_id=parent, task_kind='ROOT')
                _create_task(store, task_id=tid, task_kind=kind,
                             parent_task_id=parent, lineage_root_id=parent,
                             lineage_depth=(0 if parent is None else 1))
                out, _ = self._run_security_repair(store, task_id=tid, version=91)
                self.assertEqual(out['attempt'], 1)
                self.assertEqual(out['next_action'],
                                 'review-dispatch --kind security --version 92')
                claims = store.get(tid)['review_repair_claims']
                self.assertEqual(len(claims), 1)
                self.assertEqual(claims[0]['version'], 91)
                self.assertEqual(claims[0]['head_sha'], HEAD)

    def test_security_repair_counts_once_toward_repair_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(Path(tmp))
            _create_task(store, task_kind='ROOT')
            out, _ = self._run_security_repair(store, task_id=TASK, version=91, repair_max=1)
            self.assertEqual(out['attempt'], 1)
            # Re-running repair_review on the same failed head is refused as already claimed.
            with patch.object(review_repair.worker_dispatch, 'evaluate',
                              return_value=SimpleNamespace(allowed=True, reason_code='ALLOWED')), \
                    patch.object(review_repair.worker_availability, 'route_pause_code',
                                 return_value=None), \
                    patch.object(review_repair.worker_availability, 'fresh_quota_fail',
                                 return_value=False), \
                    patch.object(review_repair, '_current_d6_head', return_value=HEAD), \
                    patch.object(review_repair, '_read_scope_gate'), \
                    patch.object(review_repair, '_policy',
                                 return_value=SimpleNamespace(
                                     repair_max=1, test_fail_max=5, debug_after_fail=3,
                                     debug_max=3, split_max_children=3, replan_max=1,
                                     route_failure_pause_after=3)), \
                    patch.object(review_repair.shutil, 'which',
                                 return_value='/usr/local/bin/claude'), \
                    self.assertRaises(LLMToolError) as caught:
                review_repair.repair_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, current_head=HEAD,
                    github_get=lambda _p: (_ for _ in ()).throw(AssertionError('no github')))
            self.assertEqual(caught.exception.review_repair_code,
                             'REPAIR_HEAD_ALREADY_CLAIMED')
            self.assertEqual(len(store.get(TASK)['review_repair_claims']), 1)

    def test_cross_gate_separation_and_order_rule(self):
        # Security PASS does not satisfy formal gate; formal PASS does not satisfy security gate.
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(Path(tmp))
            _create_task(store)
            _seed_completed_claim(store, kind='security', status='PASS', version=91)
            updated = store.get(TASK)
            self.assertIsNone(task_advance._merge_pass_claim(updated, EXECUTOR, PR, HEAD))
            self.assertIsNotNone(task_advance._merge_security_claim(updated, EXECUTOR, PR, HEAD))

        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(Path(tmp))
            _create_task(store)
            _seed_completed_claim(store, kind='formal', status='PASS', version=1)
            updated = store.get(TASK)
            self.assertIsNotNone(task_advance._merge_pass_claim(updated, EXECUTOR, PR, HEAD))
            self.assertIsNone(task_advance._merge_security_claim(updated, EXECUTOR, PR, HEAD))

            # Order rule: when security is required and only formal exists, security comes first.
            step, codes = task_advance._advance_step(
                updated, head_sha=HEAD, executor_task=EXECUTOR, pr_number=PR,
                security_required=True)
            self.assertEqual(step, 'SECURITY_REVIEW')
            self.assertIn('SECURITY_REVIEW_ORDER_INVALID', codes)
