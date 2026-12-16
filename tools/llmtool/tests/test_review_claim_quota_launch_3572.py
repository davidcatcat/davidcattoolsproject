"""#3572: a pre-session Reviewer usage-limit launch records QUOTA_OR_USAGE_LIMIT.

Every launch result here is a fake returned to the real dispatch function with
fake runners; no Reviewer process, network or GitHub call happens. The message
shape is the Claude account's 2026-12-05 5-hour usage-limit refusal (synthetic
text, with a reset time) and carries no real credential.
"""

import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import review_dispatch, task_store, worker_availability, worker_dispatch
from llmtool.developer_routes import load_route_config
from test_claude_reviewer_synchronous_4203 import legacy_bridge_failure
from llmtool.errors import LLMToolError
import worker_policy_fixture


TASK = '3' * 32
RUN = '4' * 32
HEAD = 'a' * 40
EXECUTOR = 'executor-d6'
PR = 43
_ROLES = load_route_config()['roles']
CLAUDE_REVIEW_MODEL = _ROLES['claude-reviewer']['allowed_models'][0]
CODEX_REVIEW_MODEL = _ROLES['codex-reviewer']['allowed_models'][0]
AGY_REVIEW_MODEL = _ROLES['agy-reviewer']['allowed_models'][0]
_STUB_RULES_PREFIX = 'RULES stub for reviewer quota launch tests\nRULES_END\n\n'
_STUB_RULES_SHA256 = hashlib.sha256(_STUB_RULES_PREFIX.encode('utf-8')).hexdigest()
# The shape the Claude account printed on 2026-12-05: a 5-hour limit and a reset
# time. Synthetic text only; no credential or real account detail.
USAGE_LIMIT_MESSAGE = (
    "You've hit your 5-hour limit. "
    'Your limit resets at 2026-12-05T22:00:00Z.\n')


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
        'goal': 'test a pre-session reviewer usage-limit launch',
        'authorized_scope': ['pm-planning'],
        'criteria': [{'criterion_id': 'pm_response', 'description': 'Record result.',
                      'kind': 'ARTIFACT'}],
        'forbidden_scope': [], 'previous_digest': None,
    }
    parsed = task_store.parse_task_contract(json.dumps(contract))
    stamp = '2026-12-05T00:00:00Z'
    record = {
        'schema_version': 2, 'task_id': TASK, 'run_id': RUN,
        'pm_session_id': 'pm-test', 'pm_provider_profile': 'test',
        'pm_provider_type': 'test', 'pm_model': None,
        'pm_route_binding': {'type': 'test', 'model': None, 'base_url': None},
        'backend_session_semantics': 'NOT_STARTED', 'native_session_id': None,
        'state': 'PM_PENDING', 'created_at': stamp, 'updated_at': stamp,
        'task_contract': contract, 'task_binding': vars(parsed.binding(RUN)),
        'request': 'test a pre-session reviewer usage-limit launch',
        'request_sha256': hashlib.sha256(
            b'test a pre-session reviewer usage-limit launch').hexdigest(),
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
            'acceptance': ['Record a usage-limit claim reason.'],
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


def _no_rule_files_github_get(*, pr_number=PR, head=HEAD):
    def _get(path):
        if path == f'pulls/{pr_number}':
            return {'number': pr_number, 'head': {'sha': head}, 'base': {'sha': 'd' * 40}}
        if path == f'pulls/{pr_number}/files?per_page=100':
            return [{'filename': 'README.md'}]
        raise AssertionError(f'unexpected github_get path: {path}')
    return _get


class ReviewerQuotaLaunchClaimTests(unittest.TestCase):
    """Each launch result form refused by the account limit gives the quota reason."""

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

    def _dispatch_launch_result(self, store, proc):
        preflight = (store.get(TASK), self.executor, HEAD, 'd' * 40, 'claude-reviewer')
        with legacy_bridge_failure(store), patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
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
                    pr_number=PR, version=1, github_get=_no_rule_files_github_get(),
                    create_d6=lambda **_: None,
                    bind_session=lambda **_: None, prompt_renderer=lambda *_: 'prompt')
        return raised.exception, store.get(TASK)['review_dispatch_claim'][0]

    def _dispatch_non_claude(self, store, reviewer_key, proc):
        role = {
            'codex-reviewer': {'provider': 'codex', 'config_dir': None,
                               'model': CODEX_REVIEW_MODEL, 'effort': 'high',
                               'source': 'roles'},
            'agy-reviewer': {'provider': 'agy', 'config_dir': None,
                             'model': AGY_REVIEW_MODEL, 'effort': 'medium',
                             'source': 'roles'},
        }[reviewer_key]
        preflight = (store.get(TASK), self.executor, HEAD, 'd' * 40, reviewer_key)
        with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_review_rules',
                             return_value=(_STUB_RULES_PREFIX, _STUB_RULES_SHA256)), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             return_value=role), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=SimpleNamespace(root='/repo/reviewer')), \
                patch.object(review_dispatch.shutil, 'which', return_value='/fake/cli'), \
                patch.object(review_dispatch.developer_routes, 'role_timeout',
                             return_value=60), \
                patch.object(review_dispatch.subprocess, 'run', return_value=proc):
            with self.assertRaises(LLMToolError):
                review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=1, reviewer=reviewer_key,
                    github_get=_no_rule_files_github_get(),
                    create_d6=lambda **_: None, bind_session=lambda **_: None,
                    prompt_renderer=lambda *_: 'prompt')
        return store.get(TASK)['review_dispatch_claim'][0]

    def test_each_launch_result_form_records_the_usage_limit_reason(self):
        message = USAGE_LIMIT_MESSAGE.encode('utf-8')
        forms = (
            # The bridge printed text instead of a JSON launch receipt.
            ('unparseable_launch_receipt',
             SimpleNamespace(returncode=1, stdout=message, stderr=b'')),
            # A JSON launch receipt that names no Reviewer session.
            ('launch_receipt_reports_no_session',
             SimpleNamespace(
                 returncode=1,
                 stdout=json.dumps({'result': 'NOT_DELIVERED',
                                    'reason': 'SESSION_NOT_STARTED'}).encode('utf-8'),
                 stderr=message)),
            # A parsed DELIVERED receipt that names no Reviewer session.
            ('delivered_receipt_reports_no_session',
             SimpleNamespace(
                 returncode=0,
                 stdout=json.dumps({'result': 'DELIVERED'}).encode('utf-8'),
                 stderr=message)),
            # A JSON receipt with a generic not-started reason and no session.
            ('launch_receipt_generic_not_started',
             SimpleNamespace(
                 returncode=1,
                 stdout=json.dumps({'result': 'NOT_DELIVERED',
                                    'reason': 'REVIEWER_NOT_STARTED'}).encode('utf-8'),
                 stderr=message)),
            # The launch command exited non-zero with an unusable receipt reason.
            ('launch_command_exits_non_zero',
             SimpleNamespace(
                 returncode=1,
                 stdout=json.dumps({'result': 'FAILED',
                                    'reason': 'UNKNOWN'}).encode('utf-8'),
                 stderr=message)),
        )
        for name, proc in forms:
            with self.subTest(form=name), tempfile.TemporaryDirectory() as sub_dir:
                store = _make_store(Path(sub_dir) / 'store')
                exc, claim = self._dispatch_launch_result(store, proc)
                self.assertEqual(exc.review_dispatch_code,
                                 'REVIEW_DISPATCH_OUTCOME_UNKNOWN')
                self.assertEqual(claim['state'], 'UNKNOWN')
                self.assertEqual(claim['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
                self.assertIn(claim['unknown_reason'],
                              review_dispatch.UNKNOWN_CLAIM_REASONS)
                self.assertNotIn('failure_reason', claim)
                self.assertIsNone(claim['native_session_id'])
                # No launch output text is kept in the claim.
                self.assertNotIn('5-hour', json.dumps(claim))
                # The existing usage-limit consequences still apply.
                observations = store.get_worker_observations()
                self.assertEqual(observations['claude-reviewer']['quota']['status'],
                                 'FAIL')
                self.assertTrue(
                    worker_availability.fresh_quota_fail(store, 'claude-reviewer'))
                self.assertEqual(
                    worker_availability.quota_refusal(store, 'claude-reviewer'),
                    worker_availability.REFUSAL_CODE)

    def test_codex_and_agy_usage_limit_launches_record_the_quota_reason(self):
        message = USAGE_LIMIT_MESSAGE.encode('utf-8')
        for reviewer_key in ('codex-reviewer', 'agy-reviewer'):
            with self.subTest(reviewer=reviewer_key), \
                    tempfile.TemporaryDirectory() as sub_dir:
                store = _make_store(Path(sub_dir) / 'store')
                proc = SimpleNamespace(returncode=1, stdout=b'', stderr=message)
                claim = self._dispatch_non_claude(store, reviewer_key, proc)
                self.assertEqual(claim['state'], 'UNKNOWN')
                self.assertEqual(claim['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
                self.assertNotIn('failure_reason', claim)
                self.assertNotIn('5-hour', json.dumps(claim))

    def test_non_usage_limit_launch_causes_keep_their_existing_claims(self):
        cases = (
            ('unparseable_login_refusal',
             SimpleNamespace(returncode=1, stdout=b'not-json',
                             stderr=b'Not logged in. Please run /login'),
             'unknown_reason', 'LOGIN_REFUSED'),
            ('receipt_no_session_unknown_cause',
             SimpleNamespace(
                 returncode=1,
                 stdout=json.dumps({'result': 'NOT_DELIVERED',
                                    'reason': 'SESSION_NOT_STARTED'}).encode('utf-8'),
                 stderr=b'connection reset'),
             'failure_reason', 'SESSION_NOT_STARTED'),
            ('nonzero_unestablished_cause',
             SimpleNamespace(returncode=2, stdout=b'',
                             stderr=b'process failed without details'),
             'unknown_reason', 'CAUSE_NOT_ESTABLISHED'),
        )
        for name, proc, field, expected in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as sub_dir:
                store = _make_store(Path(sub_dir) / 'store')
                _, claim = self._dispatch_launch_result(store, proc)
                self.assertEqual(claim['state'], 'UNKNOWN')
                self.assertEqual(claim[field], expected)
                self.assertNotEqual(claim.get('unknown_reason'),
                                    'QUOTA_OR_USAGE_LIMIT')
                self.assertFalse(
                    worker_availability.fresh_quota_fail(store, 'claude-reviewer'))
                self.assertNotIn('connection reset', json.dumps(claim))
                self.assertNotIn('process failed without details', json.dumps(claim))


if __name__ == '__main__':
    unittest.main()
