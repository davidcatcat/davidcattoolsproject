"""Tests for #3475 UNKNOWN review claim cause classification."""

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
_ROLES = load_route_config()['roles']
CLAUDE_MODEL = _ROLES['claude-reviewer']['allowed_models'][0]
CODEX_MODEL = _ROLES['codex-reviewer']['allowed_models'][0]
AGY_MODEL = _ROLES['agy-reviewer']['allowed_models'][0]
_STUB_RULES_PREFIX = 'RULES stub\nRULES_END\n\n'
_STUB_RULES_SHA256 = hashlib.sha256(_STUB_RULES_PREFIX.encode('utf-8')).hexdigest()


def _real_store(tmp_path):
    contract = {
        'schema_version': 1,
        'contract_version': 1,
        'task_id': TASK,
        'goal': 'test unknown review claim cause classification',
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
        'created_at': '2026-12-04T00:00:00Z',
        'updated_at': '2026-12-04T00:00:00Z',
        'task_contract': contract,
        'task_binding': vars(parsed.binding(RUN_ID)),
        'request': 'test unknown review claim cause',
        'request_sha256': hashlib.sha256(b'test unknown review claim cause').hexdigest(),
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


class ReviewClaimCauseTests(unittest.TestCase):
    """Pin unknown_reason classification for Reviewer endings without a verdict."""

    def setUp(self):
        self.executor = SimpleNamespace(root='/repo/executor', common_dir='/repo/.git')
        self.reviewer = SimpleNamespace(root='/repo/reviewer')

    def _dispatch_with_subprocess(self, *, reviewer_key, proc_result, version=1):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = _real_store(temp_dir)
            preflight = (TASK, self.executor, HEAD, BASE, reviewer_key)
            gate = SimpleNamespace(allowed=True, reason_code='OWNER_POLICY_ALLOWED')
            role_map = {
                'reviewer': {
                    'provider': 'claude',
                    'config_dir': '/private/test-reviewer-account',
                    'model': CLAUDE_MODEL,
                    'source': 'roles',
                },
                'codex-reviewer': {
                    'provider': 'codex',
                    'config_dir': None,
                    'model': CODEX_MODEL,
                    'effort': 'high',
                    'source': 'roles',
                },
                'agy-reviewer': {
                    'provider': 'agy',
                    'config_dir': None,
                    'model': AGY_MODEL,
                    'effort': 'medium',
                    'source': 'roles',
                },
            }
            # #4203 1B: a new Claude formal review runs in the foreground; these
            # bridge-receipt cases keep driving the old launcher through it.
            from contextlib import nullcontext
            from test_claude_reviewer_synchronous_4203 import legacy_bridge_failure
            bridge = (legacy_bridge_failure(store, registered=True)
                      if reviewer_key == 'claude-reviewer' else nullcontext())
            with bridge, \
                    patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                    patch.object(review_dispatch.worker_dispatch, 'evaluate', return_value=gate), \
                    patch.object(review_dispatch, '_resolve_github_login', return_value='reviewer-user'), \
                    patch.object(review_dispatch, '_review_rules',
                                 return_value=(_STUB_RULES_PREFIX, _STUB_RULES_SHA256)), \
                    patch.object(review_dispatch.role_config, 'resolve_role',
                                 side_effect=lambda role: role_map[role]), \
                    patch.object(review_dispatch.task_completion, 'read_d6_registration',
                                 return_value=self.reviewer), \
                    patch.object(review_dispatch.shutil, 'which', return_value='/fake/cli'), \
                    patch.object(review_dispatch.developer_routes, 'role_timeout', return_value=60), \
                    patch.object(review_dispatch.subprocess, 'run', return_value=proc_result):
                with self.assertRaises(LLMToolError):
                    review_dispatch.dispatch_review(
                        store=store,
                        task_id=TASK,
                        executor_task='executor-d6',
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

    def test_claude_reviewer_causes_and_unknown(self):
        cases = (
            (
                'non_json_login_refusal',
                SimpleNamespace(returncode=1, stdout=b'', stderr=b'Not logged in. Please run /login'),
                'LOGIN_REFUSED',
            ),
            (
                'failed_receipt_login_refusal',
                SimpleNamespace(
                    returncode=1,
                    stdout=json.dumps({'result': 'FAILED', 'reason': 'LOGIN_REFUSED'}).encode('utf-8'),
                    stderr=b'',
                ),
                'LOGIN_REFUSED',
            ),
            (
                'not_delivered_without_session_login_refusal',
                SimpleNamespace(
                    returncode=1,
                    stdout=json.dumps({'result': 'NOT_DELIVERED', 'reason': 'SESSION_NOT_STARTED'}).encode('utf-8'),
                    stderr=b'Authentication failed: unauthorized',
                ),
                'LOGIN_REFUSED',
            ),
            (
                'quota_limit',
                SimpleNamespace(
                    returncode=1,
                    stdout=json.dumps({'result': 'FAILED', 'reason': 'QUOTA_OR_USAGE_LIMIT'}).encode('utf-8'),
                    stderr=b'',
                ),
                'QUOTA_OR_USAGE_LIMIT',
            ),
            (
                'not_started_exit_127',
                SimpleNamespace(returncode=127, stdout=b'', stderr=b'command not found'),
                'REVIEWER_NOT_STARTED',
            ),
            (
                'not_started_receipt',
                SimpleNamespace(
                    returncode=1,
                    stdout=json.dumps({'result': 'FAILED', 'reason': 'REVIEWER_NOT_STARTED'}).encode('utf-8'),
                    stderr=b'',
                ),
                'REVIEWER_NOT_STARTED',
            ),
            (
                'unestablished_cause',
                SimpleNamespace(
                    returncode=1,
                    stdout=json.dumps({'result': 'FAILED', 'reason': 'UNKNOWN'}).encode('utf-8'),
                    stderr=b'bridge exited unexpectedly',
                ),
                'CAUSE_NOT_ESTABLISHED',
            ),
            (
                # #3572: this 5-hour limit output is a usage-limit refusal, not a generic cause.
                'five_hour_usage_limit_message',
                SimpleNamespace(
                    returncode=1,
                    stdout=json.dumps({'result': 'FAILED', 'reason': 'UNKNOWN'}).encode('utf-8'),
                    stderr=b"You've hit your 5-hour limit. Resets at 22:00 UTC.",
                ),
                'QUOTA_OR_USAGE_LIMIT',
            ),
        )
        for index, (name, proc_result, expected_reason) in enumerate(cases, 1):
            with self.subTest(case=name):
                claim = self._dispatch_with_subprocess(
                    reviewer_key='claude-reviewer',
                    proc_result=proc_result,
                    version=index,
                )
                self.assertEqual(claim['state'], 'UNKNOWN')
                self.assertEqual(claim['unknown_reason'], expected_reason)
                self.assertIn(expected_reason, review_dispatch.UNKNOWN_CLAIM_REASONS)

    def test_codex_and_agy_reviewer_causes_and_unknown(self):
        cases = (
            (
                'login_refusal',
                SimpleNamespace(returncode=1, stdout=b'', stderr=b'Login required: status 401'),
                'LOGIN_REFUSED',
            ),
            (
                'quota_limit',
                SimpleNamespace(returncode=1, stdout=b'', stderr=b'usage limit reached'),
                'QUOTA_OR_USAGE_LIMIT',
            ),
            (
                'not_started',
                SimpleNamespace(returncode=127, stdout=b'', stderr=b'no such file or directory'),
                'REVIEWER_NOT_STARTED',
            ),
            (
                'unestablished_cause',
                SimpleNamespace(returncode=2, stdout=b'', stderr=b'process failed without details'),
                'CAUSE_NOT_ESTABLISHED',
            ),
        )
        version = 1
        for reviewer_key in ('codex-reviewer', 'agy-reviewer'):
            for name, proc_result, expected_reason in cases:
                with self.subTest(reviewer=reviewer_key, case=name):
                    claim = self._dispatch_with_subprocess(
                        reviewer_key=reviewer_key,
                        proc_result=proc_result,
                        version=version,
                    )
                    version += 1
                    self.assertEqual(claim['state'], 'UNKNOWN')
                    self.assertEqual(claim['unknown_reason'], expected_reason)


if __name__ == '__main__':
    unittest.main()
