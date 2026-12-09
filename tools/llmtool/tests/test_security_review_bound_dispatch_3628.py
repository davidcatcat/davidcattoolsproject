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
import worker_policy_fixture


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
                  actor='Codex', kind='security'):
    marker = 'PASS' if verdict == 'PASS' else 'FIX'
    displayed = 'PASS' if verdict == 'PASS' else 'FAIL'
    marker_type = 'security_review_verdict' if kind == 'security' else 'review_verdict'
    accept_line = 'SECURITY ACCEPT' if kind == 'security' else 'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT'
    binding_prefix = ('LLMTOOL-SECURITY-REVIEW-BINDING v1' if kind == 'security'
                      else 'LLMTOOL-REVIEW-BINDING v1')
    lines = [
        f'<!-- activity: type={marker_type} actor={actor} target=PM status={marker} -->',
        f'Verdict: {displayed} | Version: v{version} | HEAD: {head}',
    ]
    if verdict == 'PASS':
        lines.append(accept_line)
    else:
        lines.append('Finding: F1 [High] tools/llmtool/llmtool/review_dispatch.py:10 missing check')
    lines.append(
        f'{binding_prefix} task={task_id} run={RUN} '
        f'contract={digest} head={head}'
    )
    return '\n'.join(lines)


def _fake_github_get(*, pr_number=PR, head=HEAD, files=None):
    pr_files = ([{'filename': 'tools/llmtool/llmtool/review_dispatch.py'}]
                if files is None else files)

    def _get(path):
        if path == f'pulls/{pr_number}':
            return {'number': pr_number, 'head': {'sha': head}, 'base': {'sha': 'd' * 40}}
        if path == f'pulls/{pr_number}/files?per_page=100':
            if isinstance(pr_files, Exception):
                raise pr_files
            return pr_files
        raise AssertionError(f'unexpected github_get path: {path}')

    return _get


class SecurityReviewBoundDispatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.policy_path = worker_policy_fixture.install(self)
        self.store = task_store.TaskStore(Path(self.temp.name).resolve() / 'tasks')
        self.task = self.store.create(_make_task_record(profile='claude'))
        self.digest = self.task['task_binding']['contract_digest']
        self.executor = SimpleNamespace(
            root='/repo/worktree', common_dir='/repo/.git',
            branch='task', result_sha=HEAD,
        )
        self.reviewer = SimpleNamespace(root='/repo/reviewer-d6')
        self.posts_dir = Path(self.temp.name).resolve() / 'posts'

    def _dispatch_security(self, *, version=91, verdict='PASS', review_text=None,
                           github_get=None, task_id=TASK):
        text = review_text or _verdict_text(
            task_id=task_id, digest=self.digest, verdict=verdict, version=version,
            kind='security')
        preflight = (task_id, self.executor, HEAD, 'd' * 40, 'codex-reviewer')
        gh_get = github_get or _fake_github_get()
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
                task_id=task_id,
                executor_task=EXECUTOR,
                pr_number=PR,
                version=version,
                kind='security',
                github_get=gh_get,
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
        formal_text = _verdict_text(digest=self.digest, verdict='PASS', version=1, kind='formal')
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
                github_get=_fake_github_get(files=[{'filename': 'README.md'}]),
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

    def test_security_dispatch_requires_rule_file_or_sticky_and_refuses_unknown(self):
        with self.assertRaises(LLMToolError) as not_req:
            self._dispatch_security(
                version=91,
                github_get=_fake_github_get(files=[{'filename': 'README.md'}]),
            )
        self.assertEqual(not_req.exception.review_dispatch_code, 'SECURITY_REVIEW_NOT_REQUIRED')
        self.assertNotIn('review_dispatch_claim', self.store.get(TASK))

        with self.assertRaises(LLMToolError) as unknown_req:
            self._dispatch_security(
                version=91,
                github_get=_fake_github_get(files=RuntimeError('github down')),
            )
        self.assertEqual(unknown_req.exception.review_dispatch_code, 'SECURITY_REVIEW_REQUIRED_UNKNOWN')
        self.assertNotIn('review_dispatch_claim', self.store.get(TASK))

        # Sticky: once a security claim exists on the PR, a later head without
        # rule files still satisfies the security precondition.
        self._dispatch_security(version=91, verdict='FAIL')
        sticky_res = self._dispatch_security(
            version=92,
            verdict='PASS',
            github_get=_fake_github_get(files=[{'filename': 'README.md'}]),
        )
        self.assertEqual(sticky_res['state'], 'COMPLETED')
        self.assertEqual(sticky_res['version'], 92)

    def test_formal_dispatch_refused_before_security_pass_when_required(self):
        preflight = (TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer')
        gh_get = _fake_github_get()
        formal_text = _verdict_text(digest=self.digest, verdict='PASS', version=1, kind='formal')

        def _dispatch_formal():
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
                    version=1,
                    github_get=gh_get,
                    create_d6=lambda **_kw: None,
                    bind_session=lambda **_kw: None,
                    prompt_renderer=lambda *_a: 'formal prompt',
                    codex_runner=lambda **_kw: {
                        'thread_id': '0123456789abcdef',
                        'review_text': formal_text,
                        'verdict': 'PASS',
                    },
                )

        # Security dispatch (with kind omitted, selected by version >= 91) succeeds with FAIL.
        sec_fail_text = _verdict_text(
            task_id=TASK, digest=self.digest, verdict='FAIL', version=91, kind='security')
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
            sec_fail = review_dispatch.dispatch_review(
                store=self.store,
                task_id=TASK,
                executor_task=EXECUTOR,
                pr_number=PR,
                version=91,
                github_get=gh_get,
                create_d6=lambda **_kw: None,
                bind_session=lambda **_kw: None,
                prompt_renderer=lambda *_a: 'security prompt',
                codex_runner=lambda **_kw: {
                    'thread_id': '0123456789abcdef',
                    'review_text': sec_fail_text,
                    'verdict': 'FAIL',
                },
            )
        self.assertEqual(sec_fail['review_kind'], 'security')
        sec_recorded = review_result.record_review_result(
            store=self.store,
            task_id=TASK,
            executor_task=EXECUTOR,
            pr_number=PR,
            version=91,
        )
        self.assertEqual(sec_recorded['state'], 'REVIEW_FAIL')

        # Formal dispatch is still refused while the latest security claim is FAIL.
        with self.assertRaises(LLMToolError) as fail_err:
            _dispatch_formal()
        self.assertEqual(fail_err.exception.review_dispatch_code, 'SECURITY_REVIEW_REQUIRED')

        # Once a security PASS completes on this head, formal dispatch succeeds.
        self._dispatch_security(version=92, verdict='PASS', github_get=gh_get)
        formal_res = _dispatch_formal()
        self.assertEqual(formal_res['state'], 'COMPLETED')
        self.assertEqual(formal_res['review_kind'], 'formal')

    def test_security_dispatch_refused_after_formal_claim_at_same_head(self):
        preflight = (TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer')
        formal_text = _verdict_text(digest=self.digest, verdict='PASS', version=1, kind='formal')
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
                github_get=_fake_github_get(files=[{'filename': 'README.md'}]),
                create_d6=lambda **_kw: None,
                bind_session=lambda **_kw: None,
                prompt_renderer=lambda *_a: 'formal prompt',
                codex_runner=lambda **_kw: {
                    'thread_id': '0123456789abcdef',
                    'review_text': formal_text,
                    'verdict': 'PASS',
                },
            )
        with self.assertRaises(LLMToolError) as order_err:
            self._dispatch_security(version=91, verdict='PASS')
        self.assertEqual(order_err.exception.review_dispatch_code, 'SECURITY_REVIEW_AFTER_FORMAL')
        claims = self.store.get(TASK)['review_dispatch_claim']
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]['review_kind'], 'formal')

    def test_security_dispatch_refused_when_requirement_unknown_and_formal_waits_for_security_pass(self):
        preflight = (TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer')
        formal_text = _verdict_text(digest=self.digest, verdict='PASS', version=1, kind='formal')
        before_record = self.store.get(TASK)
        side_effects = []

        def _dispatch_formal(gh_get):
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
                    version=1,
                    kind='formal',
                    github_get=gh_get,
                    create_d6=lambda **_kw: side_effects.append('create_d6'),
                    bind_session=lambda **_kw: side_effects.append('bind_session'),
                    prompt_renderer=lambda *_a: (side_effects.append('prompt_renderer') or 'formal prompt'),
                    codex_runner=lambda **_kw: (side_effects.append('codex_runner') or {
                        'thread_id': '0123456789abcdef',
                        'review_text': formal_text,
                        'verdict': 'PASS',
                    }),
                )

        with self.assertRaises(LLMToolError) as unknown_err:
            self._dispatch_security(
                version=91,
                github_get=_fake_github_get(files=RuntimeError('github down')),
            )
        self.assertEqual(unknown_err.exception.review_dispatch_code, 'SECURITY_REVIEW_REQUIRED_UNKNOWN')
        self.assertEqual(self.store.get(TASK), before_record)
        self.assertNotIn('review_dispatch_claim', self.store.get(TASK))

        rule_gh_get = _fake_github_get(files=[{'filename': 'AGENTS.md'}])
        sec_fail = self._dispatch_security(version=91, verdict='FAIL', github_get=rule_gh_get)
        self.assertEqual(sec_fail['state'], 'COMPLETED')
        self.assertEqual(sec_fail['review_kind'], 'security')

        with self.assertRaises(LLMToolError) as req_err:
            _dispatch_formal(rule_gh_get)
        self.assertEqual(req_err.exception.review_dispatch_code, 'SECURITY_REVIEW_REQUIRED')
        self.assertEqual(side_effects, [])

        sec_res = self._dispatch_security(version=92, verdict='PASS', github_get=rule_gh_get)
        self.assertEqual(sec_res['state'], 'COMPLETED')
        self.assertEqual(sec_res['review_kind'], 'security')

        formal_res = _dispatch_formal(rule_gh_get)
        self.assertEqual(formal_res['state'], 'COMPLETED')
        self.assertEqual(formal_res['review_kind'], 'formal')

    def test_formal_dispatch_requires_security_pass_first_on_rule_file_pr_with_no_security_claim(self):
        preflight = (TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer')
        formal_text = _verdict_text(digest=self.digest, verdict='PASS', version=1, kind='formal')
        rule_gh_get = _fake_github_get(files=[{'filename': 'AGENTS.md'}])
        before_record = self.store.get(TASK)
        side_effects = []

        def _dispatch_formal():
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
                    version=1,
                    kind='formal',
                    github_get=rule_gh_get,
                    create_d6=lambda **_kw: side_effects.append('create_d6'),
                    bind_session=lambda **_kw: side_effects.append('bind_session'),
                    prompt_renderer=lambda *_a: (side_effects.append('prompt_renderer') or 'formal prompt'),
                    codex_runner=lambda **_kw: (side_effects.append('codex_runner') or {
                        'thread_id': '0123456789abcdef',
                        'review_text': formal_text,
                        'verdict': 'PASS',
                    }),
                )

        with self.assertRaises(LLMToolError) as req_err:
            _dispatch_formal()
        self.assertEqual(req_err.exception.review_dispatch_code, 'SECURITY_REVIEW_REQUIRED')
        self.assertEqual(side_effects, [])
        self.assertEqual(self.store.get(TASK), before_record)
        self.assertNotIn('review_dispatch_claim', self.store.get(TASK))

        # Security dispatch remains available and succeeds, then formal dispatch proceeds.
        sec_res = self._dispatch_security(version=91, verdict='PASS', github_get=rule_gh_get)
        self.assertEqual(sec_res['state'], 'COMPLETED')
        self.assertEqual(sec_res['review_kind'], 'security')

        formal_res = _dispatch_formal()
        self.assertEqual(formal_res['state'], 'COMPLETED')
        self.assertEqual(formal_res['review_kind'], 'formal')

    def test_formal_dispatch_refuses_unknown_pending_fail_and_older_head_pass_and_allows_non_rule_pr(self):
        formal_text = _verdict_text(digest=self.digest, verdict='PASS', version=1, kind='formal')

        def _run_formal(store, gh_get, *, head=HEAD):
            preflight = (TASK, self.executor, head, 'd' * 40, 'codex-reviewer')
            side_effects = []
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
                res = review_dispatch.dispatch_review(
                    store=store,
                    task_id=TASK,
                    executor_task=EXECUTOR,
                    pr_number=PR,
                    version=1,
                    kind='formal',
                    github_get=gh_get,
                    create_d6=lambda **_kw: side_effects.append('create_d6'),
                    bind_session=lambda **_kw: side_effects.append('bind_session'),
                    prompt_renderer=lambda *_a: (side_effects.append('prompt_renderer') or 'formal prompt'),
                    codex_runner=lambda **_kw: (side_effects.append('codex_runner') or {
                        'thread_id': '0123456789abcdef',
                        'review_text': formal_text,
                        'verdict': 'PASS',
                    }),
                )
            return res, side_effects

        with self.subTest(case='unknown_requirement'):
            with tempfile.TemporaryDirectory() as sub_dir:
                store = task_store.TaskStore(Path(sub_dir).resolve() / 'tasks')
                store.create(_make_task_record(profile='claude'))
                before = store.get(TASK)
                with self.assertRaises(LLMToolError) as err:
                    _run_formal(store, _fake_github_get(files=RuntimeError('github down')))
                self.assertEqual(err.exception.review_dispatch_code, 'SECURITY_REVIEW_REQUIRED_UNKNOWN')
                self.assertEqual(store.get(TASK), before)

        with self.subTest(case='non_rule_pr_proceeds'):
            with tempfile.TemporaryDirectory() as sub_dir:
                store = task_store.TaskStore(Path(sub_dir).resolve() / 'tasks')
                store.create(_make_task_record(profile='claude'))
                res, side_effects = _run_formal(store, _fake_github_get(files=[{'filename': 'README.md'}]))
                self.assertEqual(res['state'], 'COMPLETED')
                self.assertEqual(res['review_kind'], 'formal')
                self.assertEqual(len(side_effects), 4)

        for pending_state in ('CLAIMED', 'UNKNOWN'):
            with self.subTest(case=f'pending_{pending_state}'):
                with tempfile.TemporaryDirectory() as sub_dir:
                    store = task_store.TaskStore(Path(sub_dir).resolve() / 'tasks')
                    rec = store.create(_make_task_record(profile='claude'))
                    claimed = {
                        'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
                        'version': 91, 'state': 'CLAIMED',
                        'reviewer_task': 'reviewer-' + '1' * 20,
                        'native_session_id': None, 'account_mode': 'ROLES',
                        'claimed_at': STAMP, 'updated_at': STAMP,
                        'review_kind': 'security',
                    }
                    rec = store.compare_and_update(
                        TASK, expected={'record_sha256': rec['record_sha256']},
                        review_dispatch_claim=[claimed])
                    if pending_state == 'UNKNOWN':
                        rec = store.compare_and_update(
                            TASK, expected={'record_sha256': rec['record_sha256']},
                            review_dispatch_claim=[dict(claimed, state='UNKNOWN',
                                                        unknown_reason='CAUSE_NOT_ESTABLISHED')])
                    before = store.get(TASK)
                    with self.assertRaises(LLMToolError) as err:
                        _run_formal(store, _fake_github_get(files=[{'filename': 'AGENTS.md'}]))
                    self.assertEqual(err.exception.review_dispatch_code, 'SECURITY_REVIEW_REQUIRED')
                    self.assertEqual(store.get(TASK), before)

        with self.subTest(case='security_fail'):
            with tempfile.TemporaryDirectory() as sub_dir:
                store = task_store.TaskStore(Path(sub_dir).resolve() / 'tasks')
                rec = store.create(_make_task_record(profile='claude'))
                fail_text = _verdict_text(
                    task_id=TASK, digest=rec['task_binding']['contract_digest'],
                    verdict='FAIL', version=91, kind='security')
                claimed = {
                    'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
                    'version': 91, 'state': 'CLAIMED',
                    'reviewer_task': 'reviewer-' + '1' * 20,
                    'native_session_id': None, 'account_mode': 'ROLES',
                    'claimed_at': STAMP, 'updated_at': STAMP,
                    'review_kind': 'security',
                }
                rec = store.compare_and_update(
                    TASK, expected={'record_sha256': rec['record_sha256']},
                    review_dispatch_claim=[claimed])
                completed = dict(
                    claimed, state='COMPLETED', native_session_id='thread-1',
                    review_result={
                        'task_id': TASK, 'run_id': RUN,
                        'contract_digest': rec['task_binding']['contract_digest'],
                        'head': HEAD, 'verdict': 'FAIL', 'review_text': fail_text,
                    })
                store.compare_and_update(
                    TASK, expected={'record_sha256': rec['record_sha256']},
                    review_dispatch_claim=[completed])
                before = store.get(TASK)
                with self.assertRaises(LLMToolError) as err:
                    _run_formal(store, _fake_github_get(files=[{'filename': 'AGENTS.md'}]))
                self.assertEqual(err.exception.review_dispatch_code, 'SECURITY_REVIEW_REQUIRED')
                self.assertEqual(store.get(TASK), before)

        with self.subTest(case='older_head_security_pass'):
            with tempfile.TemporaryDirectory() as sub_dir:
                store = task_store.TaskStore(Path(sub_dir).resolve() / 'tasks')
                rec = store.create(_make_task_record(profile='claude'))
                old_head = '1' * 40
                pass_text = _verdict_text(
                    task_id=TASK, digest=rec['task_binding']['contract_digest'],
                    verdict='PASS', version=91, head=old_head, kind='security')
                claimed = {
                    'executor_task': EXECUTOR, 'pr': PR, 'head_sha': old_head,
                    'version': 91, 'state': 'CLAIMED',
                    'reviewer_task': 'reviewer-' + '1' * 20,
                    'native_session_id': None, 'account_mode': 'ROLES',
                    'claimed_at': STAMP, 'updated_at': STAMP,
                    'review_kind': 'security',
                }
                rec = store.compare_and_update(
                    TASK, expected={'record_sha256': rec['record_sha256']},
                    review_dispatch_claim=[claimed])
                completed = dict(
                    claimed, state='COMPLETED', native_session_id='thread-1',
                    review_result={
                        'task_id': TASK, 'run_id': RUN,
                        'contract_digest': rec['task_binding']['contract_digest'],
                        'head': old_head, 'verdict': 'PASS', 'review_text': pass_text,
                    })
                store.compare_and_update(
                    TASK, expected={'record_sha256': rec['record_sha256']},
                    review_dispatch_claim=[completed])
                before = store.get(TASK)
                with self.assertRaises(LLMToolError) as err:
                    _run_formal(store, _fake_github_get(files=[{'filename': 'README.md'}]))
                self.assertEqual(err.exception.review_dispatch_code, 'SECURITY_REVIEW_REQUIRED')
                self.assertEqual(store.get(TASK), before)

        with self.subTest(case='malformed_completed_security_pass'):
            with tempfile.TemporaryDirectory() as sub_dir:
                store = task_store.TaskStore(Path(sub_dir).resolve() / 'tasks')
                rec = store.create(_make_task_record(profile='claude'))
                claimed = {
                    'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
                    'version': 91, 'state': 'CLAIMED',
                    'reviewer_task': 'reviewer-' + '1' * 20,
                    'native_session_id': None, 'account_mode': 'ROLES',
                    'claimed_at': STAMP, 'updated_at': STAMP,
                    'review_kind': 'security',
                }
                rec = store.compare_and_update(
                    TASK, expected={'record_sha256': rec['record_sha256']},
                    review_dispatch_claim=[claimed])
                completed = dict(
                    claimed, state='COMPLETED', native_session_id='thread-1',
                    review_result={
                        'task_id': TASK, 'run_id': RUN,
                        'contract_digest': rec['task_binding']['contract_digest'],
                        'head': HEAD, 'verdict': 'PASS', 'review_text': '',
                    })
                store.compare_and_update(
                    TASK, expected={'record_sha256': rec['record_sha256']},
                    review_dispatch_claim=[completed])
                before = store.get(TASK)
                with self.assertRaises(LLMToolError) as err:
                    _run_formal(store, _fake_github_get(files=[{'filename': 'AGENTS.md'}]))
                self.assertEqual(err.exception.review_dispatch_code, 'SECURITY_REVIEW_REQUIRED')
                self.assertEqual(store.get(TASK), before)

    def test_formal_shaped_verdict_rejected_for_security_dispatch_and_result(self):
        formal_text = _verdict_text(digest=self.digest, verdict='PASS', version=91, kind='formal')
        raw_jsonl = (
            json.dumps({'type': 'thread.started', 'thread_id': '0123456789abcdef'}) + '\n' +
            json.dumps({
                'type': 'item.completed',
                'item': {
                    'type': 'agent_message',
                    'text': json.dumps({
                        'task_id': TASK,
                        'run_id': RUN,
                        'head': HEAD,
                        'verdict': 'PASS',
                        'review': formal_text,
                    }),
                },
            }) + '\n'
        ).encode('utf-8')
        with self.assertRaises(LLMToolError) as parse_err:
            review_dispatch._parse_codex_review_inner(
                raw_jsonl, task_id=TASK, run_id=RUN,
                contract_digest=self.digest, head=HEAD, version=91, kind='security',
            )
        self.assertEqual(parse_err.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertEqual(parse_err.exception.review_failure_reason, 'REVIEW_HEADER_MISMATCH')

        # Even if stored on a security claim, record_review_result rejects a formal-shaped verdict.
        self._dispatch_security(version=91, verdict='PASS')
        stored = self.store.get(TASK)
        claims = list(stored['review_dispatch_claim'])
        bad_claim = dict(claims[0])
        bad_claim['review_result'] = dict(bad_claim['review_result'], review_text=formal_text)
        path = self.store.root / f'{TASK}.json'
        tampered = dict(stored, review_dispatch_claim=[bad_claim])
        tampered['record_sha256'] = task_store._digest(tampered)
        path.write_bytes(task_store._json_bytes(tampered))

        with self.assertRaises(LLMToolError) as result_err:
            review_result.record_review_result(
                store=self.store,
                task_id=TASK,
                executor_task=EXECUTOR,
                pr_number=PR,
                version=91,
                kind='security',
            )
        self.assertEqual(result_err.exception.review_dispatch_code, 'REVIEW_RESULT_INVALID')

    def test_security_prompt_renderer_uses_security_marker_and_binding(self):
        formal_prompt = '\n'.join([
            f'Review PR #{PR} at exact HEAD {HEAD}.',
            f'Scope: git diff {"d" * 40}...{HEAD}',
            '<!-- activity: type=review_verdict actor=Codex target=PM status=PASS -->',
            f'Verdict: PASS | Version: v91 | HEAD: {HEAD}',
            'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT',
            f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} contract={self.digest} head={HEAD}',
        ]) + '\n'
        with patch('llmtool.task_submission_cli.run_task_review_prompt',
                   side_effect=lambda *_a, **_kw: print(formal_prompt, end='')):
            rendered = review_dispatch._render_review_prompt(
                self.store, task_id=TASK, executor_task=EXECUTOR,
                reviewer_task='reviewer-' + '1' * 20, pr_number=PR,
                version=91, kind='security',
            )
        self.assertIn('type=security_review_verdict', rendered)
        self.assertIn('SECURITY ACCEPT', rendered)
        self.assertIn('LLMTOOL-SECURITY-REVIEW-BINDING v1', rendered)
        self.assertNotIn('type=review_verdict', rendered)
        self.assertNotIn('FORMAL SECURITY/FUNCTIONAL/QA ACCEPT', rendered)


class SecurityReviewRepairTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.policy_path = worker_policy_fixture.install(self)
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
                github_get=_fake_github_get(),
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
                self.assertEqual(res['next_action'], 'review-dispatch --version 92')
                self.assertEqual(recorded_packets[0]['version'], 91)
                self.assertEqual(len(dispatched_review), 1)
                self.assertEqual(dispatched_review[0]['kind'], 'security')
                self.assertEqual(dispatched_review[0]['version'], 92)
                claims = self.store.get(tid)['review_repair_claims']
                self.assertEqual(len(claims), 1)
                self.assertEqual(claims[0]['version'], 91)


if __name__ == '__main__':
    unittest.main()
