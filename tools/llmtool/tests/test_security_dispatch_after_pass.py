"""Tests refusing a new security review at a head that already passed security review."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import (
    review_classify,
    review_dispatch,
    task_store,
)
from llmtool.errors import LLMToolError
from llmtool.task_verification import AcceptanceCriterion, CriterionKind, TaskContract

import review_trust_fixture
import worker_policy_fixture


TASK = 'a' * 32
RUN = 'b' * 32
HEAD = 'c' * 40
NEW_HEAD = 'e' * 40
EXECUTOR = 'executor-d6'
PR = 3821
STAMP = '2026-12-08T00:00:00Z'


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _make_task_record(task_id=TASK, *, head=HEAD):
    contract = TaskContract(
        schema_version=1,
        task_id=task_id,
        contract_version=1,
        previous_digest=None,
        goal='Security dispatch after pass test goal.',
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
    return {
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
        'request': 'Security dispatch after pass test.',
        'request_sha256': hashlib.sha256(b'Security dispatch after pass test.').hexdigest(),
        'response': 'Security dispatch after pass test PM response.',
        'usage': None,
        'error_code': None,
        'developer': {
            'assignment_id': 'f' * 32,
            'selection_source': 'PM',
            'state': 'DEVELOPER_RESPONDED',
            'provider_profile': 'claude',
            'provider_type': None,
            'model': None,
            'backend_session_semantics': 'NO_NATIVE_SESSION_ID_EXPOSED',
            'session_id': 'dev-session-1',
            'source_sha': head,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': ['tools/llmtool'],
            'write_paths': ['tools/llmtool'],
            'acceptance': ['Refuse security dispatch after security PASS at same head.'],
            'context_sha256': '0' * 64,
            'egress_basis': 'Bounded task context',
            'input_bytes': 10,
            'max_tokens': None,
            'artifact_format': 'unified_diff',
            'artifact': None,
            'artifact_sha256': None,
            'usage': None,
            'error_code': None,
            'owner_assignment_ref': None,
            'claude_result': {
                'executor_task_id': EXECUTOR,
                'head_sha': head,
                'recorded_at': STAMP,
            },
            'created_at': STAMP,
        },
        'pm_assignment': {
            'schema_version': 1,
            'route': 'claude',
            'risk': 'LOW',
            'goal': 'Security dispatch after pass test goal.',
            'acceptance': ['Refuse security dispatch after security PASS at same head.'],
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
                    'source_sha': head,
                    'result_head': head,
                    'changed_paths': ['tools/llmtool/llmtool/review_dispatch.py'],
                    'diff_sha256': '1' * 64,
                },
                'tests': [{'status': 'PASS', 'source_sha': head, 'exit_code': 0}],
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


def _security_verdict_text(*, digest, verdict='PASS', version=91, head=HEAD):
    marker = 'PASS' if verdict == 'PASS' else 'FIX'
    displayed = 'PASS' if verdict == 'PASS' else 'FAIL'
    lines = [
        f'<!-- activity: type=security_review_verdict actor=Codex target=PM status={marker} -->',
        f'Verdict: {displayed} | Version: v{version} | HEAD: {head}',
    ]
    if verdict == 'PASS':
        lines.append('SECURITY ACCEPT')
    else:
        lines.append('Finding: F1 [High] tools/llmtool/llmtool/review_dispatch.py:10 missing check')
    lines.append(
        f'LLMTOOL-SECURITY-REVIEW-BINDING v1 task={TASK} run={RUN} '
        f'contract={digest} head={head}'
    )
    return '\n'.join(lines)


def _fake_github_get(*, pr_number=PR, head=HEAD):
    def _get(path):
        if path == f'pulls/{pr_number}':
            return {'number': pr_number, 'head': {'sha': head}, 'base': {'sha': 'd' * 40}}
        if path == f'pulls/{pr_number}/files?per_page=100':
            return [{'filename': 'tools/llmtool/llmtool/review_dispatch.py'}]
        raise AssertionError(f'unexpected github_get path: {path}')

    return _get


class SecurityDispatchAfterPassTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.policy_path = worker_policy_fixture.install(self)
        self.store = task_store.TaskStore(Path(self.temp.name).resolve() / 'tasks')
        self.task = self.store.create(_make_task_record())
        self.digest = self.task['task_binding']['contract_digest']
        self.executor = SimpleNamespace(
            root='/repo/worktree', common_dir='/repo/.git',
            branch='task', result_sha=HEAD,
        )
        self.reviewer = SimpleNamespace(root='/repo/reviewer-d6')
        self.posts_dir = Path(self.temp.name).resolve() / 'posts'

    def _dispatch_security(self, *, version, verdict='PASS', head=HEAD,
                           create_d6=None, bind_session=None, codex_runner=None):
        text = _security_verdict_text(digest=self.digest, verdict=verdict, version=version, head=head)
        executor = SimpleNamespace(
            root='/repo/worktree', common_dir='/repo/.git',
            branch='task', result_sha=head,
        )
        preflight = (TASK, executor, head, 'd' * 40, 'codex-reviewer')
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
                github_get=_fake_github_get(head=head),
                create_d6=create_d6 or (lambda **_kw: None),
                bind_session=bind_session or (lambda **_kw: None),
                prompt_renderer=lambda *_a: 'security prompt',
                codex_runner=codex_runner or (lambda **_kw: {
                    'thread_id': '0123456789abcdef',
                    'review_text': text,
                    'verdict': verdict,
                }),
            )

    def test_security_dispatch_after_pass_is_refused_without_writes_or_session(self):
        first = self._dispatch_security(version=91, verdict='PASS')
        self.assertEqual(first['state'], 'COMPLETED')
        before_claims = self.store.get(TASK)['review_dispatch_claim']
        self.assertEqual(len(before_claims), 1)

        d6_calls = []
        bind_calls = []
        runner_calls = []
        with patch.object(self.store, 'compare_and_update', wraps=self.store.compare_and_update) as write_spy:
            with self.assertRaises(LLMToolError) as err:
                self._dispatch_security(
                    version=92,
                    verdict='PASS',
                    create_d6=lambda **kw: d6_calls.append(kw),
                    bind_session=lambda **kw: bind_calls.append(kw),
                    codex_runner=lambda **kw: runner_calls.append(kw),
                )
        self.assertEqual(err.exception.review_dispatch_code, 'SECURITY_REVIEW_ALREADY_PASSED')
        message = str(err.exception).lower()
        self.assertIn('formal review', message)
        self.assertIn('already passed', message)
        write_spy.assert_not_called()
        self.assertEqual(d6_calls, [])
        self.assertEqual(bind_calls, [])
        self.assertEqual(runner_calls, [])
        self.assertEqual(self.store.get(TASK)['review_dispatch_claim'], before_claims)

    def test_same_version_security_dispatch_after_pass_is_refused_without_writes(self):
        first = self._dispatch_security(version=91, verdict='PASS')
        self.assertEqual(first['state'], 'COMPLETED')
        before_claims = self.store.get(TASK)['review_dispatch_claim']

        d6_calls = []
        bind_calls = []
        runner_calls = []
        with patch.object(self.store, 'compare_and_update', wraps=self.store.compare_and_update) as write_spy, \
                patch.object(review_dispatch, '_ensure_verdict_posted') as post_spy:
            with self.assertRaises(LLMToolError) as err:
                self._dispatch_security(
                    version=91,
                    verdict='PASS',
                    create_d6=lambda **kw: d6_calls.append(kw),
                    bind_session=lambda **kw: bind_calls.append(kw),
                    codex_runner=lambda **kw: runner_calls.append(kw),
                )
        self.assertEqual(err.exception.review_dispatch_code, 'SECURITY_REVIEW_ALREADY_PASSED')
        message = str(err.exception).lower()
        self.assertIn('formal review', message)
        self.assertIn('already passed', message)
        write_spy.assert_not_called()
        post_spy.assert_not_called()
        self.assertEqual(d6_calls, [])
        self.assertEqual(bind_calls, [])
        self.assertEqual(runner_calls, [])
        self.assertEqual(self.store.get(TASK)['review_dispatch_claim'], before_claims)

    def test_unsettled_claimed_security_claim_keeps_unknown_transition(self):
        claimed = {
            'executor_task': EXECUTOR,
            'pr': PR,
            'head_sha': HEAD,
            'version': 91,
            'state': 'CLAIMED',
            'reviewer_task': 'reviewer-claimed-91',
            'native_session_id': None,
            'account_mode': 'ROLES',
            'claimed_at': STAMP,
            'updated_at': STAMP,
            'rules_sha256': 'e' * 64,
            'review_kind': 'security',
        }
        stored = self.store.get(TASK)
        self.store.compare_and_update(
            TASK,
            expected={'record_sha256': stored['record_sha256']},
            review_dispatch_claim=[claimed],
        )

        result = self._dispatch_security(version=91, verdict='PASS')
        self.assertEqual(result['state'], 'UNKNOWN')
        self.assertEqual(result['unknown_reason'], 'CAUSE_NOT_ESTABLISHED')
        self.assertEqual(self.store.get(TASK)['review_dispatch_claim'][0]['state'], 'UNKNOWN')

    def test_security_dispatch_after_fix_or_fail_at_same_head_is_admitted(self):
        for idx, verdict in enumerate(('FIX', 'FAIL')):
            with self.subTest(verdict=verdict):
                temp = tempfile.TemporaryDirectory()
                self.addCleanup(temp.cleanup)
                self.store = task_store.TaskStore(Path(temp.name).resolve() / 'tasks')
                self.task = self.store.create(_make_task_record())
                self.digest = self.task['task_binding']['contract_digest']

                first = self._dispatch_security(version=91 + idx * 2, verdict=verdict)
                self.assertEqual(first['state'], 'COMPLETED')
                second = self._dispatch_security(version=92 + idx * 2, verdict='PASS')
                self.assertEqual(second['state'], 'COMPLETED')
                self.assertEqual(second['version'], 92 + idx * 2)
                self.assertEqual(len(self.store.get(TASK)['review_dispatch_claim']), 2)

    def test_security_dispatch_at_head_with_no_security_claim_is_admitted(self):
        self.assertIsNone(self.store.get(TASK).get('review_dispatch_claim'))
        dispatched = self._dispatch_security(version=91, verdict='PASS')
        self.assertEqual(dispatched['state'], 'COMPLETED')
        self.assertEqual(dispatched['version'], 91)

    def test_security_pass_at_other_head_does_not_refuse_new_head(self):
        first = self._dispatch_security(version=91, verdict='PASS', head=HEAD)
        self.assertEqual(first['state'], 'COMPLETED')

        second = self._dispatch_security(version=92, verdict='PASS', head=NEW_HEAD)
        self.assertEqual(second['state'], 'COMPLETED')
        self.assertEqual(second['head_sha'], NEW_HEAD)
        self.assertEqual(second['version'], 92)

    def _append_claim_via_claimed(self, final_claim):
        stored = self.store.get(TASK)
        claims = list(stored['review_dispatch_claim'])
        claimed = {
            k: v for k, v in final_claim.items()
            if k not in ('review_result', 'usage', 'usage_unknown')
        }
        claimed['state'] = 'CLAIMED'
        claimed['native_session_id'] = None
        updated = self.store.compare_and_update(
            TASK,
            expected={'record_sha256': stored['record_sha256']},
            review_dispatch_claim=claims + [claimed],
        )
        self.store.compare_and_update(
            TASK,
            expected={'record_sha256': updated['record_sha256']},
            review_dispatch_claim=claims + [final_claim],
        )

    def test_lost_security_attempt_after_pass_still_refuses(self):
        self._dispatch_security(version=91, verdict='PASS')
        lost_attempt = {
            'executor_task': EXECUTOR,
            'pr': PR,
            'head_sha': HEAD,
            'version': 92,
            'state': 'UNKNOWN',
            'reviewer_task': 'reviewer-lost-92',
            'native_session_id': None,
            'account_mode': 'ROLES',
            'claimed_at': STAMP,
            'updated_at': STAMP,
            'rules_sha256': 'e' * 64,
            'review_kind': 'security',
        }
        self._append_claim_via_claimed(lost_attempt)

        with patch.object(self.store, 'compare_and_update', wraps=self.store.compare_and_update) as write_spy:
            with self.assertRaises(LLMToolError) as err:
                self._dispatch_security(version=93, verdict='PASS')
        self.assertEqual(err.exception.review_dispatch_code, 'SECURITY_REVIEW_ALREADY_PASSED')
        write_spy.assert_not_called()

    def test_newest_security_claim_verdict_uses_shared_classifier(self):
        self._dispatch_security(version=91, verdict='PASS')
        stored = self.store.get(TASK)
        claims = list(stored['review_dispatch_claim'])
        with patch.object(
                review_classify, 'classify_stored_verdict',
                return_value=review_classify.UNKNOWN) as classify_spy:
            self.assertFalse(
                review_dispatch._head_has_security_pass(stored, claims, PR, HEAD)
            )
        classify_spy.assert_called_once_with(claims[0])

        # A PASS followed by a COMPLETED FAIL has FAIL as its newest claim, so a retry is admitted.
        fail_claim = dict(claims[0], version=92, reviewer_task='reviewer-fail-92')
        fail_claim['review_result'] = dict(
            claims[0]['review_result'],
            verdict='FAIL',
            review_text=_security_verdict_text(digest=self.digest, verdict='FAIL', version=92),
        )
        self._append_claim_via_claimed(fail_claim)
        retried = self._dispatch_security(version=93, verdict='PASS')
        self.assertEqual(retried['state'], 'COMPLETED')
        self.assertEqual(retried['version'], 93)
