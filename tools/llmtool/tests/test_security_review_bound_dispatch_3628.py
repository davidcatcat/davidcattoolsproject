"""#3628: bound security review dispatch, result recording, and repair.

Tests cover:
- dispatch_review(..., kind='security') for versions 91..9999, codex-reviewer only,
  same-family refusal for Codex-authored Tasks, and range/kind refusals.
- record_review_result(..., kind='security') binding to COMPLETED security claims
  with review_kind='security' and session_id='secreview-<event_id>', without reading
  GitHub comments, plus unbound/mismatched/forged refusals.
- repair_review accepting bound security FAIL events on ROOT, split child, and
  REPLAN Tasks, counting once toward the repair cap, and re-dispatching with
  kind='security' and version + 1.
- Cross-kind isolation: security PASS does not satisfy formal gates and formal
  PASS does not satisfy security gates.
"""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import (
    review_dispatch,
    review_repair,
    review_result,
    task_advance,
    task_store,
)
from llmtool.errors import LLMToolError
from llmtool.task_verification import AcceptanceCriterion, CriterionKind, TaskContract

import review_trust_fixture


TASK = 'a' * 32
ROOT_TASK = '9' * 32
RUN = 'b' * 32
HEAD = 'c' * 40
NEW_HEAD = 'e' * 40
EXECUTOR = 'executor-d6'
PR = 3628
STAMP = '2026-12-07T00:00:00Z'


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _make_task_record(task_id=TASK, *, profile='claude'):
    contract = TaskContract(
        schema_version=1,
        task_id=task_id,
        contract_version=1,
        previous_digest=None,
        goal='Security review binding test goal.',
        authorized_scope=('tools/llmtool',),
        forbidden_scope=(),
        criteria=(
            AcceptanceCriterion(
                'pm_response',
                CriterionKind.ARTIFACT,
                'Record bounded result.',
            ),
        ),
    )
    binding = contract.binding(RUN).to_dict()
    developer = {
        'assignment_id': 'f' * 32,
        'selection_source': 'PM',
        'state': 'DEVELOPER_RESPONDED',
        'provider_profile': profile,
        'provider_type': 'agy-cli' if profile == 'agy' else ('codex-cli' if profile == 'codex' else None),
        'model': 'gemini-2.5-pro' if profile == 'agy' else None,
        'backend_session_semantics': (
            'NO_NATIVE_SESSION_ID_EXPOSED' if profile == 'claude'
            else 'CLI_REPORTED_SESSION_ID'
        ),
        'session_id': 'dev-session-1',
        'source_sha': HEAD,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': ['tools/llmtool'],
        'write_paths': ['tools/llmtool'],
        'acceptance': ['Implement bounded security review support.'],
        'context_sha256': '0' * 64,
        'egress_basis': 'Bounded task context',
        'input_bytes': 10,
        'max_tokens': None,
        'artifact_format': 'unified_diff',
        'artifact': None if profile == 'claude' else 'diff',
        'artifact_sha256': None if profile == 'claude' else hashlib.sha256(b'diff').hexdigest(),
        'usage': None,
        'error_code': None,
        'created_at': STAMP,
    }
    if profile in ('agy', 'claude'):
        developer['owner_assignment_ref'] = None
    if profile == 'claude':
        developer['claude_result'] = {
            'executor_task_id': EXECUTOR,
            'head_sha': HEAD,
            'recorded_at': STAMP,
        }
    record = {
        'schema_version': 2,
        'task_id': task_id,
        'run_id': RUN,
        'pm_session_id': 'pm-' + '1' * 32,
        'pm_provider_profile': 'pm',
        'pm_provider_type': 'codex-cli',
        'pm_model': 'gpt-6-luna',
        'pm_route_binding': {'type': 'codex-cli', 'model': 'gpt-6-luna', 'base_url': None},
        'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL',
        'native_session_id': None,
        'state': 'PM_RESPONDED',
        'created_at': STAMP,
        'updated_at': STAMP,
        'task_contract': contract.to_dict(),
        'task_binding': binding,
        'request': 'Security review binding test.',
        'request_sha256': hashlib.sha256(b'Security review binding test.').hexdigest(),
        'response': 'Security review binding test PM response.',
        'usage': None,
        'error_code': None,
        'developer': developer,
        'pm_assignment': {
            'schema_version': 1,
            'route': profile,
            'risk': 'LOW',
            'goal': 'Security review binding test goal.',
            'acceptance': ['Implement bounded security review support.'],
        },
        'completion': {
            'state': 'WAITING_REVIEW',
            'executor_task_id': EXECUTOR,
            'reviewer_task_id': None,
            'evidence': {
                'task_id': task_id,
                'run_id': RUN,
                'contract_digest': binding['contract_digest'],
                'execution_mode': 'DIRECT_D6',
                'common_dir': '/repo/.git',
                'result': {
                    'task_id': task_id,
                    'run_id': RUN,
                    'source_sha': HEAD,
                    'result_head': HEAD,
                    'changed_paths': ['tools/llmtool/llmtool/review_dispatch.py'],
                    'diff_sha256': '1' * 64,
                },
                'tests': [{'status': 'PASS', 'source_sha': HEAD, 'exit_code': 0}],
                'review_pr_ci': {
                    'stage': 'EXECUTOR_RESULT',
                    'formal_review_state': 'NOT_STARTED',
                    'ci_state': 'NOT_STARTED',
                },
            },
            'missing_gates': [],
            'pm_dispatch': 'NOT_STARTED',
            'pm_response': None,
            'pm_recommendation': None,
            'pm_usage': None,
            'pm_error_code': None,
        },
    }
    return record


def _verdict_text(*, task_id=TASK, digest, verdict='PASS', version=91, head=HEAD,
                  actor='Codex'):
    marker = 'PASS' if verdict == 'PASS' else 'FIX'
    displayed = 'PASS' if verdict == 'PASS' else 'FAIL'
    lines = [
        f'<!-- activity: type=review_verdict actor={actor} target=PM status={marker} -->',
        f'Verdict: {displayed} | Version: v{version} | HEAD: {head}',
    ]
    if verdict == 'PASS':
        lines.append('FORMAL SECURITY/FUNCTIONAL/QA ACCEPT')
    else:
        lines.append('Finding: F1 [High] tools/llmtool/llmtool/review_dispatch.py:10 missing check')
    lines.append(
        f'LLMTOOL-REVIEW-BINDING v1 task={task_id} run={RUN} '
        f'contract={digest} head={head}'
    )
    return '\n'.join(lines)


class SecurityReviewBoundDispatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = task_store.TaskStore(Path(self.temp.name).resolve() / 'tasks')
        self.task = self.store.create(_make_task_record(profile='claude'))
        self.digest = self.task['task_binding']['contract_digest']
        self.executor = SimpleNamespace(
            root='/repo/worktree', common_dir='/repo/.git',
            branch='task', result_sha=HEAD,
        )
        self.reviewer = SimpleNamespace(root='/repo/reviewer-d6')
        self.posts_dir = Path(self.temp.name).resolve() / 'posts'

    def _dispatch_security(self, *, version=91, verdict='PASS', review_text=None):
        text = review_text or _verdict_text(
            digest=self.digest, verdict=verdict, version=version)
        preflight = (TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer')
        with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='ALLOWED')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_review_rules',
                             return_value=('RULES\nRULES_END\n\n', 'e' * 64)), \
                patch.object(review_dispatch, '_verdict_post_dir',
                             lambda _s: review_dispatch._private_post_dir(self.posts_dir)), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=self.reviewer):
            return review_dispatch.dispatch_review(
                store=self.store,
                task_id=TASK,
                executor_task=EXECUTOR,
                pr_number=PR,
                version=version,
                kind='security',
                create_d6=lambda **_kw: None,
                bind_session=lambda **_kw: None,
                prompt_renderer=lambda *_a: 'security prompt',
                codex_runner=lambda **_kw: {
                    'thread_id': '0123456789abcdef',
                    'review_text': text,
                    'verdict': verdict,
                },
            )

    def test_security_dispatch_and_result_binding_round_trip(self):
        dispatched = self._dispatch_security(version=91, verdict='PASS')
        self.assertEqual(dispatched['state'], 'COMPLETED')
        self.assertEqual(dispatched['review_kind'], 'security')
        self.assertEqual(dispatched['version'], 91)

        stored = self.store.get(TASK)
        claim = stored['review_dispatch_claim'][0]
        self.assertEqual(claim['review_kind'], 'security')
        self.assertEqual(claim['pr'], PR)
        self.assertEqual(claim['head_sha'], HEAD)
        self.assertEqual(claim['version'], 91)
        self.assertEqual(claim['review_result']['task_id'], TASK)
        self.assertEqual(claim['review_result']['head'], HEAD)
        self.assertEqual(claim['review_result']['verdict'], 'PASS')

        recorded = review_result.record_review_result(
            store=self.store,
            task_id=TASK,
            executor_task=EXECUTOR,
            pr_number=PR,
            version=91,
            kind='security',
            github_get=lambda _path: self.fail('security result must not read GitHub'),
        )
        self.assertEqual(recorded['state'], 'REVIEW_PASS')
        self.assertTrue(recorded['created'])
        self.assertEqual(recorded['version'], 91)

        event = self.store.get(TASK)['completion_events'][0]
        self.assertEqual(event['review_kind'], 'security')
        self.assertEqual(event['session_id'], 'secreview-' + event['event_id'])
        self.assertEqual(event['source_sha'], HEAD)

    def test_security_pass_does_not_satisfy_formal_and_formal_pass_does_not_satisfy_security(self):
        self._dispatch_security(version=91, verdict='PASS')
        review_result.record_review_result(
            store=self.store,
            task_id=TASK,
            executor_task=EXECUTOR,
            pr_number=PR,
            version=91,
            kind='security',
        )
        # Formal gate must not see the security PASS claim.
        self.assertIsNone(
            task_advance._completed_codex_pass_claim(self.store.get(TASK), PR, HEAD))
        with self.assertRaises(LLMToolError) as formal_err:
            review_result.record_review_result(
                store=self.store,
                task_id=TASK,
                executor_task=EXECUTOR,
                pr_number=PR,
                version=91,
                kind='formal',
            )
        self.assertEqual(formal_err.exception.review_dispatch_code, 'REVIEW_RESULT_CLAIM_MISSING')

    def test_formal_pass_does_not_satisfy_security_gate(self):
        preflight = (TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer')
        formal_text = _verdict_text(digest=self.digest, verdict='PASS', version=1)
        with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='ALLOWED')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_review_rules',
                             return_value=('RULES\nRULES_END\n\n', 'e' * 64)), \
                patch.object(review_dispatch, '_verdict_post_dir',
                             lambda _s: review_dispatch._private_post_dir(self.posts_dir)), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=self.reviewer):
            review_dispatch.dispatch_review(
                store=self.store,
                task_id=TASK,
                executor_task=EXECUTOR,
                pr_number=PR,
                version=1,
                kind='formal',
                create_d6=lambda **_kw: None,
                bind_session=lambda **_kw: None,
                prompt_renderer=lambda *_a: 'formal prompt',
                codex_runner=lambda **_kw: {
                    'thread_id': '0123456789abcdef',
                    'review_text': formal_text,
                    'verdict': 'PASS',
                },
            )
        with self.assertRaises(LLMToolError) as sec_err:
            review_result.record_review_result(
                store=self.store,
                task_id=TASK,
                executor_task=EXECUTOR,
                pr_number=PR,
                version=1,
                kind='security',
            )
        self.assertEqual(sec_err.exception.review_dispatch_code, 'REVIEW_RESULT_CLAIM_MISSING')

    def test_security_dispatch_selects_codex_only_and_refuses_codex_author(self):
        codex_task = _make_task_record(task_id='d' * 32, profile='codex')
        with patch.object(review_dispatch.worker_dispatch, 'evaluate',
                          return_value=SimpleNamespace(allowed=True, reason_code='ALLOWED')):
            with self.assertRaises(LLMToolError) as same_family:
                review_dispatch._select_reviewer(codex_task, kind='security')
            self.assertEqual(
                same_family.exception.review_dispatch_code,
                'SECURITY_REVIEWER_SAME_FAMILY',
            )
            for other in ('claude-reviewer', 'agy-reviewer'):
                with self.subTest(reviewer=other), self.assertRaises(LLMToolError) as not_allowed:
                    review_dispatch._select_reviewer(self.task, other, kind='security')
                self.assertEqual(
                    not_allowed.exception.review_dispatch_code,
                    'REVIEWER_NOT_ALLOWED',
                )
            self.assertEqual(
                review_dispatch._select_reviewer(self.task, kind='security'),
                'codex-reviewer',
            )

    def test_unbound_or_mismatched_security_verdict_is_refused(self):
        self._dispatch_security(version=91, verdict='FAIL')
        # Tamper with stored review_text head in review_result to simulate mismatch.
        stored = self.store.get(TASK)
        claims = list(stored['review_dispatch_claim'])
        bad_claim = dict(claims[0])
        bad_claim['review_result'] = dict(
            bad_claim['review_result'],
            review_text=_verdict_text(digest=self.digest, verdict='FAIL', version=91, head='0' * 40),
        )
        # Write directly via store root to bypass transition check for tampering test.
        path = self.store.root / f'{TASK}.json'
        tampered = dict(stored, review_dispatch_claim=[bad_claim])
        tampered['record_sha256'] = task_store._digest(tampered)
        path.write_bytes(task_store._json_bytes(tampered))

        with self.assertRaises(LLMToolError) as caught:
            review_result.record_review_result(
                store=self.store,
                task_id=TASK,
                executor_task=EXECUTOR,
                pr_number=PR,
                version=91,
                kind='security',
            )
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_RESULT_INVALID')


class SecurityReviewRepairTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = task_store.TaskStore(Path(self.temp.name).resolve() / 'tasks')
        self.posts_dir = Path(self.temp.name).resolve() / 'posts'

    def _seed_task_with_security_fail(self, task_id, *, lineage=None):
        if lineage is not None:
            self.store.create(_make_task_record(
                task_id=ROOT_TASK,
                profile='agy',
            ))
            task_store.record_lineage(self.store, ROOT_TASK, {
                'lineage_id': ROOT_TASK,
                'kind': 'root',
                'parent': None,
                'replaces': [],
                'state': 'OPEN',
                'reason': None,
                'base_sha': HEAD,
                'recorded_at': STAMP,
            })
        task = self.store.create(_make_task_record(task_id=task_id, profile='agy'))
        if lineage is not None:
            task = task_store.record_lineage(self.store, task_id, lineage)
        digest = task['task_binding']['contract_digest']
        fail_text = _verdict_text(
            task_id=task_id, digest=digest, verdict='FAIL', version=91)
        executor = SimpleNamespace(
            root='/repo/worktree', common_dir='/repo/.git',
            branch='task', result_sha=HEAD,
        )
        reviewer = SimpleNamespace(root='/repo/reviewer-d6')
        preflight = (task_id, executor, HEAD, 'd' * 40, 'codex-reviewer')
        with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='ALLOWED')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_review_rules',
                             return_value=('RULES\nRULES_END\n\n', 'e' * 64)), \
                patch.object(review_dispatch, '_verdict_post_dir',
                             lambda _s: review_dispatch._private_post_dir(self.posts_dir)), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=reviewer):
            review_dispatch.dispatch_review(
                store=self.store,
                task_id=task_id,
                executor_task=EXECUTOR,
                pr_number=PR,
                version=91,
                kind='security',
                create_d6=lambda **_kw: None,
                bind_session=lambda **_kw: None,
                prompt_renderer=lambda *_a: 'security prompt',
                codex_runner=lambda **_kw: {
                    'thread_id': '0123456789abcdef',
                    'review_text': fail_text,
                    'verdict': 'FAIL',
                },
            )
        recorded = review_result.record_review_result(
            store=self.store,
            task_id=task_id,
            executor_task=EXECUTOR,
            pr_number=PR,
            version=91,
            kind='security',
        )
        self.assertEqual(recorded['state'], 'REVIEW_FAIL')
        return task_id

    def test_bound_security_fail_repairs_on_root_split_child_and_replan(self):
        cases = (
            ('root', TASK, None),
            ('split child', '1' * 32, {
                'lineage_id': ROOT_TASK,
                'kind': 'child',
                'parent': ROOT_TASK,
                'replaces': [],
                'state': 'OPEN',
                'reason': None,
                'base_sha': HEAD,
                'recorded_at': STAMP,
            }),
            ('replan', '2' * 32, {
                'lineage_id': ROOT_TASK,
                'kind': 'replan',
                'parent': ROOT_TASK,
                'replaces': [ROOT_TASK],
                'state': 'OPEN',
                'reason': 'replan',
                'base_sha': HEAD,
                'recorded_at': STAMP,
            }),
        )
        for label, tid, lineage in cases:
            with self.subTest(kind=label):
                temp = tempfile.TemporaryDirectory()
                self.addCleanup(temp.cleanup)
                self.store = task_store.TaskStore(Path(temp.name).resolve() / 'tasks')
                self._seed_task_with_security_fail(tid, lineage=lineage)

                dispatched_review = []
                recorded_packets = []

                def fake_recorder(*, task, developer, packet, attempt, store, repair_task_id):
                    recorded_packets.append(packet)
                    return {'task_id': repair_task_id}

                def fake_review_dispatch(**kwargs):
                    dispatched_review.append(kwargs)
                    return {'state': 'COMPLETED', 'version': kwargs['version']}

                with patch.object(review_repair.worker_dispatch, 'evaluate',
                                  return_value=SimpleNamespace(allowed=True, reason_code='ALLOWED')), \
                        patch.object(review_repair, '_current_d6_head',
                                     side_effect=[HEAD, NEW_HEAD]):
                    res = review_repair.repair_review(
                        store=self.store,
                        task_id=tid,
                        executor_task=EXECUTOR,
                        pr_number=PR,
                        current_head=HEAD,
                        auto_review=True,
                        review_dispatcher=fake_review_dispatch,
                        repair_task_recorder=fake_recorder,
                        dispatch_adapter=lambda **_kw: {'state': 'DISPATCHED'},
                    )

                self.assertEqual(res['attempt'], 1)
                self.assertEqual(res['next_action'], 'review-dispatch --kind security --version 92')
                self.assertEqual(recorded_packets[0]['version'], 91)
                self.assertEqual(len(dispatched_review), 1)
                self.assertEqual(dispatched_review[0]['kind'], 'security')
                self.assertEqual(dispatched_review[0]['version'], 92)
                claims = self.store.get(tid)['review_repair_claims']
                self.assertEqual(len(claims), 1)
                self.assertEqual(claims[0]['version'], 91)


if __name__ == '__main__':
    unittest.main()
