"""#3826: codex-reviewer QUOTA_OR_USAGE_LIMIT records a quota FAIL observation."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from llmtool import review_dispatch, task_store, worker_availability, worker_dispatch  # noqa: E402
from llmtool.developer_routes import load_route_config  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402
import worker_policy_fixture  # noqa: E402


TASK = '5' * 32
RUN = '6' * 32
HEAD = 'b' * 40
BASE = 'd' * 40
EXECUTOR = 'executor-d6'
REVIEWER = 'reviewer-' + 'c' * 20
SESSION = '01234567-89ab-cdef-0123-456789abcdef'
PR = 44
_ROLES = load_route_config()['roles']
CLAUDE_REVIEW_MODEL = _ROLES['claude-reviewer']['allowed_models'][0]
CODEX_REVIEW_MODEL = _ROLES['codex-reviewer']['allowed_models'][0]
AGY_REVIEW_MODEL = _ROLES['agy-reviewer']['allowed_models'][0]
_STUB_RULES_PREFIX = 'RULES stub for codex reviewer quota tests\nRULES_END\n\n'
_STUB_RULES_SHA256 = hashlib.sha256(_STUB_RULES_PREFIX.encode('utf-8')).hexdigest()
USAGE_LIMIT_MESSAGE = (
    "You've hit your 5-hour limit. "
    'Your limit resets at 2026-12-08T22:00:00Z.\n'
)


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


def _make_store(root, *, provider_profile='agy', model='gemini-2.5-pro'):
    contract = {
        'schema_version': 1, 'contract_version': 1, 'task_id': TASK,
        'goal': 'test codex reviewer quota observation',
        'authorized_scope': ['pm-planning'],
        'criteria': [{'criterion_id': 'pm_response', 'description': 'Record result.',
                      'kind': 'ARTIFACT'}],
        'forbidden_scope': [], 'previous_digest': None,
    }
    parsed = task_store.parse_task_contract(json.dumps(contract))
    stamp = '2026-12-08T00:00:00Z'
    provider_type = {
        'agy': 'agy-cli',
        'claude': 'claude-cli',
        'codex': 'codex-cli',
    }.get(provider_profile, provider_profile)
    record = {
        'schema_version': 2, 'task_id': TASK, 'run_id': RUN,
        'pm_session_id': 'pm-test', 'pm_provider_profile': 'test',
        'pm_provider_type': 'test', 'pm_model': None,
        'pm_route_binding': {'type': 'test', 'model': None, 'base_url': None},
        'backend_session_semantics': 'NOT_STARTED', 'native_session_id': None,
        'state': 'PM_PENDING', 'created_at': stamp, 'updated_at': stamp,
        'task_contract': contract, 'task_binding': vars(parsed.binding(RUN)),
        'request': 'test codex reviewer quota observation',
        'request_sha256': hashlib.sha256(
            b'test codex reviewer quota observation').hexdigest(),
        'response': None, 'usage': None, 'error_code': None,
        'developer': {
            'assignment_id': 'e' * 32, 'selection_source': 'PM',
            'state': 'DEVELOPER_RESPONDED',
            'provider_profile': provider_profile,
            'provider_type': provider_type,
            'model': model,
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-session', 'source_sha': HEAD,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': ['tools/llmtool'], 'write_paths': ['tools/llmtool'],
            'acceptance': ['Record codex-reviewer quota FAIL.'],
            'context_sha256': 'f' * 64,
            'egress_basis': 'Bounded task context', 'input_bytes': 1,
            'max_tokens': None, 'artifact_format': 'unified_diff',
            'artifact': 'diff',
            'artifact_sha256': hashlib.sha256(b'diff').hexdigest(),
            'usage': None, 'error_code': None, 'created_at': stamp,
        },
        'pm_assignment': None,
        'completion': {
            'state': 'WAITING_REVIEW',
            'executor_task_id': EXECUTOR,
            'reviewer_task_id': None,
            'evidence': {'common_dir': '/repo/.git'},
            'missing_gates': [],
            'pm_dispatch': 'NOT_STARTED',
            'pm_response': None,
            'pm_recommendation': None,
            'pm_usage': None,
            'pm_error_code': None,
        },
    }
    if provider_profile in ('agy', 'claude'):
        record['developer']['owner_assignment_ref'] = None
    store = task_store.TaskStore(Path(root).resolve())
    store.create(record)
    return store


def _no_rule_files_github_get(*, pr_number=PR, head=HEAD):
    def _get(path):
        if path == f'pulls/{pr_number}':
            return {'number': pr_number, 'head': {'sha': head}, 'base': {'sha': BASE}}
        if path == f'pulls/{pr_number}/files?per_page=100':
            return [{'filename': 'README.md'}]
        raise AssertionError(f'unexpected github_get path: {path}')
    return _get


class CodexReviewerQuotaTests(unittest.TestCase):
    """#3826: codex-reviewer QUOTA_OR_USAGE_LIMIT records a quota FAIL observation."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        _install_worker_policy(self)
        self.executor = SimpleNamespace(
            root='/repo/executor',
            common_dir='/repo/.git',
            branch='llmtool/executor-d6',
            result_sha=HEAD,
        )
        self.snap = SimpleNamespace(
            clean=True,
            head=HEAD,
            root='/repo/executor',
            common_dir='/repo/.git',
            branch='llmtool/executor-d6',
        )

    def _role_for(self, reviewer_key):
        return {
            'codex-reviewer': {'provider': 'codex', 'config_dir': None,
                               'model': CODEX_REVIEW_MODEL, 'effort': 'high',
                               'source': 'roles'},
            'claude-reviewer': {'provider': 'claude', 'config_dir': '/private/reviewer-account',
                                'model': CLAUDE_REVIEW_MODEL, 'effort': 'medium',
                                'source': 'roles'},
            'agy-reviewer': {'provider': 'agy', 'config_dir': None,
                             'model': AGY_REVIEW_MODEL, 'effort': 'medium',
                             'source': 'roles'},
        }[reviewer_key]

    def _dispatch_with_fake_launcher(self, store, *, reviewer_key, proc, version=1,
                                     kind='formal', reviewer_arg=None):
        with patch.object(review_dispatch.task_completion, 'read_d6_registration',
                          return_value=self.executor), \
                patch.object(review_dispatch.task_completion, 'collect_git_snapshot',
                             return_value=self.snap), \
                patch.object(review_dispatch.task_completion, '_github_get',
                             side_effect=_no_rule_files_github_get()), \
                patch('llmtool.review_result.security_required',
                      return_value=(kind == 'security')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_review_rules',
                             return_value=(_STUB_RULES_PREFIX, _STUB_RULES_SHA256)), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             side_effect=lambda name: self._role_for(
                                 'claude-reviewer' if name == 'reviewer' else name)), \
                patch.object(review_dispatch.shutil, 'which', return_value='/fake/cli'), \
                patch.object(review_dispatch.developer_routes, 'role_timeout',
                             return_value=60), \
                patch.object(review_dispatch.subprocess, 'run', return_value=proc):
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=version, kind=kind,
                    reviewer=reviewer_arg if reviewer_arg is not None else reviewer_key,
                    github_get=_no_rule_files_github_get(),
                    create_d6=lambda **_: None, bind_session=lambda **_: None,
                    prompt_renderer=lambda *_: 'prompt')
        return raised.exception, store.get(TASK)['review_dispatch_claim'][-1]

    def test_codex_formal_and_security_quota_refusal_records_quota_fail(self):
        proc = SimpleNamespace(
            returncode=1, stdout=b'', stderr=USAGE_LIMIT_MESSAGE.encode('utf-8'))
        for kind, version in (('formal', 1), ('security', 91)):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as sub_dir:
                store = _make_store(Path(sub_dir) / 'store', provider_profile='agy')
                exc, claim = self._dispatch_with_fake_launcher(
                    store, reviewer_key='codex-reviewer', proc=proc,
                    version=version, kind=kind)
                self.assertEqual(exc.review_dispatch_code, 'REVIEW_DISPATCH_OUTCOME_UNKNOWN')
                self.assertEqual(claim['state'], 'UNKNOWN')
                self.assertEqual(claim['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
                self.assertNotIn('failure_reason', claim)
                self.assertNotIn('5-hour', json.dumps(claim))
                observations = store.get_worker_observations()
                self.assertEqual(observations['codex-reviewer']['quota']['status'], 'FAIL')
                self.assertNotIn('5-hour', json.dumps(observations))
                self.assertTrue(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))
                self.assertEqual(
                    worker_availability.quota_refusal(store, 'codex-reviewer'),
                    worker_availability.REFUSAL_CODE,
                )

    def test_after_codex_quota_fail_selection_and_dispatch_behaviour(self):
        proc = SimpleNamespace(
            returncode=1, stdout=b'', stderr=USAGE_LIMIT_MESSAGE.encode('utf-8'))

        # 1) Non-Claude author: implicit formal choice selects claude-reviewer and dispatches.
        with tempfile.TemporaryDirectory() as sub_dir:
            store = _make_store(Path(sub_dir) / 'non_claude', provider_profile='agy')
            self._dispatch_with_fake_launcher(
                store, reviewer_key='codex-reviewer', proc=proc, version=1, kind='formal')
            self.assertTrue(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))
            self.assertFalse(worker_availability.fresh_quota_fail(store, 'claude-reviewer'))

            agy_task = store.get(TASK)
            self.assertEqual(
                review_dispatch._select_reviewer(agy_task, store=store, kind='formal'),
                'claude-reviewer',
            )
            created, launched = [], []
            with patch.object(review_dispatch.task_completion, 'read_d6_registration',
                              return_value=self.executor), \
                    patch.object(review_dispatch.task_completion, 'collect_git_snapshot',
                                 return_value=self.snap), \
                    patch.object(review_dispatch.task_completion, '_github_get',
                                 side_effect=_no_rule_files_github_get()), \
                    patch('llmtool.review_result.security_required', return_value=False), \
                    patch.object(review_dispatch, '_resolve_github_login',
                                 return_value='reviewer-user'), \
                    patch.object(review_dispatch, '_review_rules',
                                 return_value=(_STUB_RULES_PREFIX, _STUB_RULES_SHA256)), \
                    patch.object(review_dispatch.role_config, 'resolve_role',
                                 return_value=self._role_for('claude-reviewer')):
                dispatched = review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=2, kind='formal',
                    github_get=_no_rule_files_github_get(),
                    create_d6=lambda **kw: created.append(kw),
                    dispatch_session=lambda **kw: launched.append(kw) or SESSION,
                    bind_session=lambda **_: None,
                    prompt_renderer=lambda *_: 'prompt')
            self.assertEqual(dispatched['state'], 'DISPATCHED')
            self.assertEqual(dispatched['version'], 2)
            self.assertEqual(len(created), 1)
            self.assertEqual(created[0]['reviewer_key'], 'claude-reviewer')
            self.assertEqual(len(launched), 1)

        # 2) Claude author: implicit formal choice refuses WORKER_QUOTA_UNAVAILABLE.
        with tempfile.TemporaryDirectory() as sub_dir:
            store = _make_store(
                Path(sub_dir) / 'claude_author',
                provider_profile='claude', model='claude-sonnet-4-6')
            self._dispatch_with_fake_launcher(
                store, reviewer_key='codex-reviewer', proc=proc, version=1, kind='formal')
            claude_task = store.get(TASK)
            with self.assertRaises(LLMToolError) as sel_exc:
                review_dispatch._select_reviewer(claude_task, store=store, kind='formal')
            self.assertEqual(
                sel_exc.exception.review_dispatch_code,
                worker_availability.REFUSAL_CODE,
            )
            created, launched = [], []
            with self.assertRaises(LLMToolError) as disp_exc:
                review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=2, kind='formal',
                    create_d6=lambda **kw: created.append(kw),
                    dispatch_session=lambda **kw: launched.append(kw) or SESSION,
                    bind_session=lambda **_: None,
                    prompt_renderer=lambda *_: 'prompt')
            self.assertEqual(
                disp_exc.exception.review_dispatch_code,
                worker_availability.REFUSAL_CODE,
            )
            self.assertEqual(created, [])
            self.assertEqual(launched, [])
            self.assertEqual(len(store.get(TASK)['review_dispatch_claim']), 1)

        # 3) Security choice: refuses WORKER_QUOTA_UNAVAILABLE and starts no review.
        with tempfile.TemporaryDirectory() as sub_dir:
            store = _make_store(Path(sub_dir) / 'security_choice', provider_profile='agy')
            self._dispatch_with_fake_launcher(
                store, reviewer_key='codex-reviewer', proc=proc, version=91, kind='security')
            agy_task = store.get(TASK)
            with self.assertRaises(LLMToolError) as sel_exc:
                review_dispatch._select_reviewer(agy_task, store=store, kind='security')
            self.assertEqual(
                sel_exc.exception.review_dispatch_code,
                worker_availability.REFUSAL_CODE,
            )
            created, launched = [], []
            with self.assertRaises(LLMToolError) as disp_exc:
                review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=92, kind='security',
                    create_d6=lambda **kw: created.append(kw),
                    dispatch_session=lambda **kw: launched.append(kw) or SESSION,
                    bind_session=lambda **_: None,
                    prompt_renderer=lambda *_: 'prompt')
            self.assertEqual(
                disp_exc.exception.review_dispatch_code,
                worker_availability.REFUSAL_CODE,
            )
            self.assertEqual(created, [])
            self.assertEqual(launched, [])
            self.assertEqual(len(store.get(TASK)['review_dispatch_claim']), 1)

    def test_codex_other_unknown_reasons_and_other_worker_key_record_nothing(self):
        other_cases = (
            ('login_refused',
             SimpleNamespace(returncode=1, stdout=b'',
                             stderr=b'Not logged in. Please run /login'),
             'unknown_reason', 'LOGIN_REFUSED'),
            ('reviewer_not_started',
             SimpleNamespace(returncode=127, stdout=b'', stderr=b'command not found'),
             'unknown_reason', 'REVIEWER_NOT_STARTED'),
            ('cause_not_established',
             SimpleNamespace(returncode=2, stdout=b'', stderr=b'connection reset'),
             'unknown_reason', 'CAUSE_NOT_ESTABLISHED'),
            ('output_not_jsonl',
             SimpleNamespace(returncode=0, stdout=b'not-jsonl', stderr=b''),
             'failure_reason', 'OUTPUT_NOT_JSONL'),
        )
        for name, proc, field, expected in other_cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as sub_dir:
                store = _make_store(Path(sub_dir) / 'other_reason')
                _, claim = self._dispatch_with_fake_launcher(
                    store, reviewer_key='codex-reviewer', proc=proc)
                self.assertEqual(claim['state'], 'UNKNOWN')
                self.assertEqual(claim[field], expected)
                self.assertNotEqual(claim.get('unknown_reason'), 'QUOTA_OR_USAGE_LIMIT')
                self.assertEqual(
                    store.get_worker_observations()['codex-reviewer']['quota']['status'],
                    'UNKNOWN',
                )
                self.assertFalse(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))

        # QUOTA_OR_USAGE_LIMIT at a different worker key records nothing.
        with tempfile.TemporaryDirectory() as sub_dir:
            store = _make_store(Path(sub_dir) / 'other_worker')
            proc = SimpleNamespace(
                returncode=1, stdout=b'', stderr=USAGE_LIMIT_MESSAGE.encode('utf-8'))
            _, claim = self._dispatch_with_fake_launcher(
                store, reviewer_key='agy-reviewer', proc=proc)
            self.assertEqual(claim['state'], 'UNKNOWN')
            self.assertEqual(claim['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
            observations = store.get_worker_observations()
            self.assertEqual(observations['agy-reviewer']['quota']['status'], 'UNKNOWN')
            self.assertEqual(observations['codex-reviewer']['quota']['status'], 'UNKNOWN')
            self.assertFalse(worker_availability.fresh_quota_fail(store, 'agy-reviewer'))
            self.assertFalse(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))
            self.assertIsNone(worker_availability.observe_reviewer(
                store, 'agy-reviewer', task_id=TASK, reviewer_task=REVIEWER,
                reason='QUOTA_OR_USAGE_LIMIT'))
            self.assertIsNone(worker_availability.observe_reviewer(
                store, 'codex-developer', task_id=TASK, reviewer_task=REVIEWER,
                reason='QUOTA_OR_USAGE_LIMIT'))

    def test_codex_reviewer_freshness_30m_and_stated_reset(self):
        now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)

        with tempfile.TemporaryDirectory() as sub_dir:
            store = _make_store(Path(sub_dir) / 'default_30m')
            result = worker_availability.observe_reviewer(
                store, 'codex-reviewer', task_id=TASK, reviewer_task=REVIEWER,
                reason='QUOTA_OR_USAGE_LIMIT', now=now)
            self.assertEqual(result, worker_availability.QUOTA_EXHAUSTED)
            entry = store.get_worker_observations()['codex-reviewer']['quota']
            self.assertEqual(entry['status'], 'FAIL')
            self.assertEqual(entry['fresh_until'], worker_availability._stamp(now + worker_availability.FRESH_FOR))
            self.assertTrue(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))

            expired = now - timedelta(minutes=31)
            worker_availability.observe_reviewer(
                store, 'codex-reviewer', task_id=TASK, reviewer_task=REVIEWER,
                reason='QUOTA_OR_USAGE_LIMIT', now=expired)
            self.assertEqual(
                store.get_worker_observations()['codex-reviewer']['quota']['status'],
                'UNKNOWN',
            )
            self.assertFalse(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))

        with tempfile.TemporaryDirectory() as sub_dir:
            store = _make_store(Path(sub_dir) / 'stated_reset')
            observed = now - timedelta(minutes=45)
            later_reset = now + timedelta(minutes=75)
            worker_availability.observe_reviewer(
                store, 'codex-reviewer', task_id=TASK, reviewer_task=REVIEWER,
                reason='QUOTA_OR_USAGE_LIMIT', now=observed,
                reset_at=worker_availability._stamp(later_reset))
            entry = store.get_worker_observations()['codex-reviewer']['quota']
            self.assertEqual(entry['status'], 'FAIL')
            self.assertEqual(entry['fresh_until'], worker_availability._stamp(later_reset))
            self.assertTrue(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))

            earlier_reset = now + timedelta(minutes=10)
            worker_availability.observe_reviewer(
                store, 'codex-reviewer', task_id=TASK, reviewer_task=REVIEWER,
                reason='QUOTA_OR_USAGE_LIMIT', now=now,
                reset_at=worker_availability._stamp(earlier_reset))
            self.assertEqual(
                store.get_worker_observations()['codex-reviewer']['quota']['fresh_until'],
                worker_availability._stamp(earlier_reset),
            )
            self.assertTrue(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))

            past_observed = now - timedelta(minutes=20)
            past_reset = past_observed + timedelta(minutes=10)
            worker_availability.observe_reviewer(
                store, 'codex-reviewer', task_id=TASK, reviewer_task=REVIEWER,
                reason='QUOTA_OR_USAGE_LIMIT', now=past_observed,
                reset_at=worker_availability._stamp(past_reset))
            self.assertEqual(
                store.get_worker_observations()['codex-reviewer']['quota']['status'],
                'UNKNOWN',
            )
            self.assertFalse(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))


if __name__ == '__main__':
    unittest.main()
