"""#3407: pre-session Claude Reviewer quota/limit refusals classify as QUOTA_OR_USAGE_LIMIT."""

import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import review_dispatch, task_store, worker_availability, worker_dispatch
from llmtool.developer_routes import load_route_config
from llmtool.errors import LLMToolError
import worker_policy_fixture


TASK = '1' * 32
RUN = '2' * 32
HEAD = 'a' * 40
EXECUTOR = 'executor-d6'
REVIEWER = 'reviewer-' + 'b' * 20
SESSION = '01234567-89ab-cdef-0123-456789abcdef'
PR = 42
CLAUDE_REVIEW_MODEL = load_route_config()['roles']['claude-reviewer']['allowed_models'][0]
_STUB_RULES_PREFIX = 'RULES stub for reviewer quota tests\nRULES_END\n\n'
_STUB_RULES_SHA256 = hashlib.sha256(_STUB_RULES_PREFIX.encode('utf-8')).hexdigest()


def _install_worker_policy(testcase):
    worker_policy_fixture.install(testcase)
    repository = patch.object(
        worker_dispatch,
        'repository_config',
        return_value={
            'slug': 'davidcatcat/davidcattoolsproject',
            'dispatch_issue': 289,
            'dispatch_evidence_pr': 283,
        },
    )
    repository.start()
    testcase.addCleanup(repository.stop)


def _make_store(root):
    contract = {
        'schema_version': 1, 'contract_version': 1, 'task_id': TASK,
        'goal': 'test claude reviewer quota classification',
        'authorized_scope': ['pm-planning'],
        'criteria': [{'criterion_id': 'pm_response', 'description': 'Record result.',
                      'kind': 'ARTIFACT'}],
        'forbidden_scope': [], 'previous_digest': None,
    }
    parsed = task_store.parse_task_contract(json.dumps(contract))
    stamp = '2026-12-03T00:00:00Z'
    record = {
        'schema_version': 2, 'task_id': TASK, 'run_id': RUN,
        'pm_session_id': 'pm-test', 'pm_provider_profile': 'test',
        'pm_provider_type': 'test', 'pm_model': None,
        'pm_route_binding': {'type': 'test', 'model': None, 'base_url': None},
        'backend_session_semantics': 'NOT_STARTED', 'native_session_id': None,
        'state': 'PM_PENDING', 'created_at': stamp, 'updated_at': stamp,
        'task_contract': contract, 'task_binding': vars(parsed.binding(RUN)),
        'request': 'test claude reviewer quota classification',
        'request_sha256': hashlib.sha256(b'test claude reviewer quota classification').hexdigest(),
        'response': None, 'usage': None, 'error_code': None,
        'developer': {
            'assignment_id': 'e' * 32, 'selection_source': 'PM',
            'state': 'DEVELOPER_RESPONDED',
            'provider_profile': 'codex',
            'provider_type': 'codex-cli',
            'model': 'gpt-6-luna',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-session', 'source_sha': HEAD,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': ['tools/llmtool'], 'write_paths': ['tools/llmtool'],
            'acceptance': ['Classify pre-session claude-reviewer quota refusals.'],
            'context_sha256': 'f' * 64,
            'egress_basis': 'Bounded task context', 'input_bytes': 1,
            'max_tokens': None, 'artifact_format': 'unified_diff',
            'artifact': 'diff',
            'artifact_sha256': hashlib.sha256(b'diff').hexdigest(),
            'usage': None, 'error_code': None, 'created_at': stamp,
        },
        'pm_assignment': None, 'completion': None,
    }
    store = task_store.TaskStore(Path(root).resolve())
    store.create(record)
    return store


class ClaudeReviewerQuotaClassifyTests(unittest.TestCase):
    """#3407: pre-session Claude Reviewer quota refusals record QUOTA_OR_USAGE_LIMIT and FAIL."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        _install_worker_policy(self)
        self.executor = SimpleNamespace(root='/repo/executor', common_dir='/repo/.git')

    def _claude_role(self):
        return {
            'provider': 'claude',
            'config_dir': '/private/reviewer-account',
            'model': CLAUDE_REVIEW_MODEL,
            'effort': 'medium',
            'source': 'roles',
        }

    def _dispatch_claude_expecting_unknown(self, store, *, proc):
        preflight = (store.get(TASK), self.executor, HEAD, 'd' * 40, 'claude-reviewer')
        with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_review_rules',
                             return_value=(_STUB_RULES_PREFIX, _STUB_RULES_SHA256)), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             return_value=self._claude_role()), \
                patch.object(review_dispatch.subprocess, 'run', return_value=proc):
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=1, create_d6=lambda **_: None,
                    bind_session=lambda **_: None, prompt_renderer=lambda *_: 'prompt')
        return raised.exception, store.get(TASK)['review_dispatch_claim'][0]

    def test_claude_pre_session_quota_refusal_records_unknown_reason_and_quota_fail(self):
        cases = (
            ('non_json_usage_limit_stderr',
             b'not-json', b'usage limit reached for this fake account', 1, 'usage limit'),
            ('non_json_rate_limit_stdout',
             b'rate limit reached', b'', 1, 'rate limit'),
            ('launch_failed_spend_limit_stderr',
             json.dumps({'result': 'NOT_DELIVERED', 'reason': 'LAUNCH_FAILED'}).encode('utf-8'),
             b'spend limit reached', 1, 'spend limit'),
            ('session_not_started_no_id_usage_limit',
             json.dumps({'result': 'NOT_DELIVERED', 'reason': 'SESSION_NOT_STARTED'}).encode('utf-8'),
             b'usage limit reached', 1, 'usage limit'),
        )
        for name, stdout_bytes, stderr_bytes, rc, leaked_phrase in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as sub_dir:
                store = _make_store(Path(sub_dir) / 'store')
                proc = SimpleNamespace(returncode=rc, stdout=stdout_bytes, stderr=stderr_bytes)
                exc, claim = self._dispatch_claude_expecting_unknown(store, proc=proc)
                self.assertEqual(exc.review_dispatch_code, 'REVIEW_DISPATCH_OUTCOME_UNKNOWN')
                self.assertEqual(claim['state'], 'UNKNOWN')
                self.assertEqual(claim['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
                self.assertNotIn('failure_reason', claim)
                self.assertIsNone(claim['native_session_id'])
                self.assertNotIn(leaked_phrase, json.dumps(claim))
                observations = store.get_worker_observations()
                self.assertEqual(observations['claude-reviewer']['quota']['status'], 'FAIL')
                self.assertNotIn(leaked_phrase, json.dumps(observations))
                self.assertTrue(worker_availability.fresh_quota_fail(store, 'claude-reviewer'))
                self.assertEqual(
                    worker_availability.quota_refusal(store, 'claude-reviewer'),
                    worker_availability.REFUSAL_CODE,
                )

    def test_claude_non_quota_launch_failures_keep_current_reasons_and_no_quota_fail(self):
        cases = (
            ('owner_paused_even_with_stderr',
             json.dumps({'result': 'REJECTED', 'reason': 'OWNER_PAUSED'}).encode('utf-8'),
             b'usage limit reached', 1, 'unknown_reason', 'REVIEWER_NOT_STARTED', None),
            ('launch_failed_connection_reset',
             json.dumps({'result': 'NOT_DELIVERED', 'reason': 'LAUNCH_FAILED'}).encode('utf-8'),
             b'connection reset', 1, 'unknown_reason', 'CAUSE_NOT_ESTABLISHED', None),
            ('session_not_started_no_quota',
             json.dumps({'result': 'NOT_DELIVERED', 'reason': 'SESSION_NOT_STARTED'}).encode('utf-8'),
             b'connection reset', 1, 'failure_reason', 'SESSION_NOT_STARTED', None),
            ('session_not_started_with_session_and_quota',
             json.dumps({
                 'result': 'NOT_DELIVERED',
                 'reason': 'SESSION_NOT_STARTED',
                 'actual_session_id': SESSION,
             }).encode('utf-8'),
             b'usage limit reached', 1, 'failure_reason', 'SESSION_NOT_STARTED', SESSION),
            ('non_json_unexpected_failure',
             b'not-json', b'unexpected failure', 1, 'unknown_reason', 'CAUSE_NOT_ESTABLISHED', None),
        )
        for name, stdout_bytes, stderr_bytes, rc, field, expected_val, expected_sid in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as sub_dir:
                store = _make_store(Path(sub_dir) / 'store')
                proc = SimpleNamespace(returncode=rc, stdout=stdout_bytes, stderr=stderr_bytes)
                _, claim = self._dispatch_claude_expecting_unknown(store, proc=proc)
                self.assertEqual(claim['state'], 'UNKNOWN')
                self.assertEqual(claim[field], expected_val)
                self.assertEqual(claim['native_session_id'], expected_sid)
                self.assertFalse(worker_availability.fresh_quota_fail(store, 'claude-reviewer'))

    def test_observe_reviewer_only_writes_for_claude_reviewer_quota(self):
        store = _make_store(Path(self.temp.name) / 'observe_store')
        self.assertIsNone(worker_availability.observe_reviewer(
            store, 'codex-reviewer', task_id=TASK, reviewer_task=REVIEWER,
            reason='QUOTA_OR_USAGE_LIMIT'))
        self.assertIsNone(worker_availability.observe_reviewer(
            store, 'claude-reviewer', task_id=TASK, reviewer_task=REVIEWER,
            reason='CAUSE_NOT_ESTABLISHED'))
        self.assertEqual(
            store.get_worker_observations()['claude-reviewer']['quota']['status'],
            'UNKNOWN',
        )
        self.assertEqual(
            worker_availability.observe_reviewer(
                store, 'claude-reviewer', task_id=TASK, reviewer_task=REVIEWER,
                reason='QUOTA_OR_USAGE_LIMIT'),
            worker_availability.QUOTA_EXHAUSTED,
        )
        self.assertTrue(worker_availability.fresh_quota_fail(store, 'claude-reviewer'))


if __name__ == '__main__':
    unittest.main()
