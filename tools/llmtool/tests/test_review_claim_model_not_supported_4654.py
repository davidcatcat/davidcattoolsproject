"""Tests for #4654 MODEL_NOT_SUPPORTED unknown review claim classification."""

import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import review_dispatch, task_store
from llmtool.developer_routes import load_route_config
from llmtool.errors import LLMToolError


TASK = 'a' * 32
RUN_ID = 'b' * 32
HEAD = 'c' * 40
BASE = 'd' * 40
EXECUTOR = 'executor-d6'
REVIEWER = 'reviewer-' + 'e' * 20
CODEX_MODEL = load_route_config()['roles']['codex-reviewer']['allowed_models'][0]
_STUB_RULES_PREFIX = 'RULES stub\nRULES_END\n\n'
_STUB_RULES_SHA256 = hashlib.sha256(_STUB_RULES_PREFIX.encode('utf-8')).hexdigest()


def _real_store(tmp_path):
    contract = {
        'schema_version': 1,
        'contract_version': 1,
        'task_id': TASK,
        'goal': 'test model-not-supported review claim classification',
        'authorized_scope': ['pm-planning'],
        'criteria': [{
            'criterion_id': 'pm_response',
            'description': 'Record the selected PM response or a truthful unavailable outcome.',
            'kind': 'ARTIFACT',
        }],
        'forbidden_scope': [],
        'previous_digest': None,
    }
    parsed = task_store.parse_task_contract(json.dumps(contract))
    record = {
        'schema_version': 2,
        'task_id': TASK,
        'run_id': RUN_ID,
        'pm_session_id': 'pm-test',
        'pm_provider_profile': 'test',
        'pm_provider_type': 'test',
        'pm_model': None,
        'pm_route_binding': {'type': 'test', 'model': None, 'base_url': None},
        'backend_session_semantics': 'NOT_STARTED',
        'native_session_id': None,
        'state': 'PM_PENDING',
        'created_at': '2026-12-20T00:00:00Z',
        'updated_at': '2026-12-20T00:00:00Z',
        'task_contract': contract,
        'task_binding': vars(parsed.binding(RUN_ID)),
        'request': 'test model-not-supported review claim classification',
        'request_sha256': hashlib.sha256(
            b'test model-not-supported review claim classification').hexdigest(),
        'response': None,
        'usage': None,
        'error_code': None,
        'developer': None,
        'pm_assignment': None,
        'completion': None,
    }
    store = task_store.TaskStore(Path(tmp_path).resolve())
    store.create(record)
    return store


def _no_rule_files_github_get(*, pr_number=42, head=HEAD):
    def _get(path):
        if path == f'pulls/{pr_number}':
            return {'number': pr_number, 'head': {'sha': head}, 'base': {'sha': BASE}}
        if path == f'pulls/{pr_number}/files?per_page=100':
            return [{'filename': 'README.md'}]
        raise AssertionError(f'unexpected github_get path: {path}')
    return _get


class ReviewClaimModelNotSupportedTests(unittest.TestCase):
    """Pin MODEL_NOT_SUPPORTED classification and TaskStore validation."""

    def setUp(self):
        self.executor = SimpleNamespace(root='/repo/executor', common_dir='/repo/.git')
        self.reviewer = SimpleNamespace(root='/repo/reviewer')

    def _dispatch_codex_with_subprocess(self, *, proc_result, version=1):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = _real_store(temp_dir)
            preflight = (store.get(TASK), self.executor, HEAD, BASE, 'codex-reviewer')
            gate = SimpleNamespace(allowed=True, reason_code='OWNER_POLICY_ALLOWED')
            codex_role = {
                'provider': 'codex',
                'config_dir': None,
                'model': CODEX_MODEL,
                'effort': 'high',
                'source': 'roles',
            }
            with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                    patch.object(review_dispatch.worker_dispatch, 'evaluate', return_value=gate), \
                    patch.object(review_dispatch, '_resolve_github_login', return_value='reviewer-user'), \
                    patch.object(review_dispatch, '_review_rules',
                                 return_value=(_STUB_RULES_PREFIX, _STUB_RULES_SHA256)), \
                    patch.object(review_dispatch.role_config, 'resolve_role',
                                 return_value=codex_role), \
                    patch.object(review_dispatch.task_completion, 'read_d6_registration',
                                 return_value=self.reviewer), \
                    patch.object(review_dispatch.shutil, 'which', return_value='/fake/cli'), \
                    patch.object(review_dispatch.developer_routes, 'role_timeout', return_value=60), \
                    patch.object(review_dispatch.subprocess, 'run', return_value=proc_result):
                with self.assertRaises(LLMToolError):
                    review_dispatch.dispatch_review(
                        store=store,
                        task_id=TASK,
                        executor_task=EXECUTOR,
                        pr_number=42,
                        version=version,
                        github_get=_no_rule_files_github_get(),
                        create_d6=lambda **_: None,
                        bind_session=lambda **_: None,
                        prompt_renderer=lambda *_: 'bound prompt',
                    )
            reopened = task_store.TaskStore(Path(temp_dir).resolve())
            claims = reopened.get(TASK)['review_dispatch_claim']
            self.assertEqual(len(claims), 1)
            return claims[0]

    def test_codex_model_not_supported_classified_without_storing_text(self):
        line = b"The 'example-model' model is not supported when using Codex with a ChatGPT account."
        claim = self._dispatch_codex_with_subprocess(
            proc_result=SimpleNamespace(returncode=1, stdout=b'', stderr=line),
        )
        self.assertEqual(claim['state'], 'UNKNOWN')
        self.assertEqual(claim['unknown_reason'], 'MODEL_NOT_SUPPORTED')
        self.assertNotIn('failure_reason', claim)
        self.assertIn('MODEL_NOT_SUPPORTED', review_dispatch.UNKNOWN_CLAIM_REASONS)
        serialized = json.dumps(claim)
        self.assertNotIn('example-model', serialized)
        self.assertNotIn('ChatGPT account', serialized)

    def test_nonzero_exit_classifier_precedence_and_variants(self):
        cases = (
            (
                'codex_model_not_supported',
                b'',
                b"The 'example-model' model is not supported when using Codex with a ChatGPT account.",
                1,
                'MODEL_NOT_SUPPORTED',
            ),
            (
                'model_not_available',
                b'',
                b'The requested model is not available.',
                1,
                'MODEL_NOT_SUPPORTED',
            ),
            (
                'model_does_not_exist',
                b'',
                b"Error: model 'example-model' does not exist",
                1,
                'MODEL_NOT_SUPPORTED',
            ),
            (
                'model_not_supported_beats_login_and_not_started',
                b'command not found',
                b"The 'example-model' model is not supported; status 401",
                127,
                'MODEL_NOT_SUPPORTED',
            ),
            (
                'quota_still_wins_over_model_not_supported',
                b'usage limit reached',
                b"The 'example-model' model is not supported",
                1,
                'QUOTA_OR_USAGE_LIMIT',
            ),
            (
                'quota_keeps_reason',
                b'',
                b'usage limit reached',
                1,
                'QUOTA_OR_USAGE_LIMIT',
            ),
            (
                'login_keeps_reason',
                b'',
                b'Login required: status 401',
                1,
                'LOGIN_REFUSED',
            ),
        )
        for name, stdout, stderr, returncode, expected in cases:
            with self.subTest(case=name):
                self.assertEqual(
                    review_dispatch._nonzero_exit_claim_reason(
                        stdout, stderr, returncode=returncode, session_seen=False),
                    expected,
                )

    def test_quota_and_login_outputs_keep_their_reasons_in_dispatch(self):
        for name, stderr, expected in (
            ('quota', b'usage limit reached', 'QUOTA_OR_USAGE_LIMIT'),
            ('login', b'Login required: status 401', 'LOGIN_REFUSED'),
        ):
            with self.subTest(case=name):
                claim = self._dispatch_codex_with_subprocess(
                    proc_result=SimpleNamespace(returncode=1, stdout=b'', stderr=stderr),
                )
                self.assertEqual(claim['state'], 'UNKNOWN')
                self.assertEqual(claim['unknown_reason'], expected)

    def test_stored_claim_with_model_not_supported_passes_task_store_validation(self):
        stamp = '2026-12-20T00:00:00Z'
        claim = {
            'executor_task': EXECUTOR,
            'pr': 42,
            'head_sha': HEAD,
            'version': 1,
            'state': 'UNKNOWN',
            'reviewer_task': REVIEWER,
            'native_session_id': None,
            'account_mode': 'ROLES',
            'claimed_at': stamp,
            'updated_at': stamp,
            'unknown_reason': 'MODEL_NOT_SUPPORTED',
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            store = _real_store(temp_dir)
            store.compare_and_update(
                TASK,
                expected={'review_dispatch_claim': None},
                review_dispatch_claim=[claim],
            )
            reopened = task_store.TaskStore(Path(temp_dir).resolve())
            stored_claims = reopened.get(TASK)['review_dispatch_claim']
            self.assertEqual(stored_claims, [claim])


if __name__ == '__main__':
    unittest.main()
