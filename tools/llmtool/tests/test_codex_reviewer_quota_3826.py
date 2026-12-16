"""#3826: codex-reviewer QUOTA_OR_USAGE_LIMIT records a quota FAIL observation.

Every launch result here is a fake returned to the real dispatch function; no
Reviewer process, network or GitHub call happens. The usage-limit message is
synthetic text and carries no credential. Reviewer selection runs for real
inside an injected preflight, against the stored worker observations.
"""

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
# Synthetic usage-limit refusal text; no credential or real account detail.
USAGE_LIMIT_MESSAGE = (
    "You've hit your 5-hour limit. "
    'Your limit resets at 2026-12-08T22:00:00Z.\n'
)
_ALLOWED = SimpleNamespace(allowed=True, reason_code='')
# A non-zero Codex or AGY Reviewer exit keeps its own dispatch code; the claim
# records the closed-list unknown_reason.
_LAUNCH_REFUSED = 'REVIEW_NOT_POSTED'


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
        'goal': 'test codex reviewer quota observation',
        'authorized_scope': ['pm-planning'],
        'criteria': [{'criterion_id': 'pm_response', 'description': 'Record result.',
                      'kind': 'ARTIFACT'}],
        'forbidden_scope': [], 'previous_digest': None,
    }
    parsed = task_store.parse_task_contract(json.dumps(contract))
    stamp = '2026-12-08T00:00:00Z'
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
            'provider_profile': 'codex',
            'provider_type': 'codex-cli',
            'model': 'gpt-6-luna',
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
        'pm_assignment': None, 'completion': None,
    }
    store = task_store.TaskStore(Path(root).resolve())
    store.create(record)
    return store


def _author(task, author):
    """The stored Task with the author route the selection test needs.

    ``non_claude`` is an OpenCode route with no recorded model (family
    'other': neither Claude nor Codex); ``claude`` is a Claude-family author.
    """
    developer = dict(task['developer'])
    if author == 'non_claude':
        developer.update(provider_profile='opencode', provider_type='opencode-cli',
                         model=None)
    elif author == 'claude':
        developer.update(provider_profile='claude', provider_type='claude-cli',
                         model=None)
    else:
        raise AssertionError(author)
    return dict(task, developer=developer)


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
        # Every temporary file or directory made during the test (including the
        # AGY Reviewer's private work directory) lands under this test's temp dir.
        tempdir = patch.object(tempfile, 'tempdir', self.temp.name)
        tempdir.start()
        self.addCleanup(tempdir.stop)
        _install_worker_policy(self)
        # The shipped policy.json order and route map are fixed. The Owner
        # policy stub that allows every Reviewer is applied only around
        # dispatch and selection (``_policy_allows_reviewers``), never while
        # ``_make_store`` creates the Task: TaskStore.create audits the real
        # policy decision, which the stub cannot stand in for.
        for target, attribute, value in (
                (review_dispatch.repair_policy, 'formal_reviewer_order',
                 ['codex-reviewer', 'claude-reviewer']),
                (review_dispatch.repair_policy, 'formal_reviewer_by_author_route', {})):
            patcher = patch.object(target, attribute, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.executor = SimpleNamespace(root='/repo/executor', common_dir='/repo/.git')

    @staticmethod
    def _policy_allows_reviewers():
        """The Owner policy allows every Reviewer, so only the quota layer decides."""
        return patch.object(worker_dispatch, 'evaluate', return_value=_ALLOWED)

    def _select(self, task, store, kind):
        """The real implicit Reviewer choice for ``task`` against ``store``."""
        with self._policy_allows_reviewers():
            return review_dispatch._select_reviewer(task, store=store, kind=kind)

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

    def _preflight_for(self, author):
        """A preflight that runs the real Reviewer selection for ``author``."""
        def _preflight(store, task_id, executor_task, pr_number, version, *,
                       task=None, reviewer=None, kind='formal'):
            stored = task if task is not None else store.get(task_id)
            reviewer_key = review_dispatch._select_reviewer(
                _author(stored, author), reviewer, store=store, kind=kind)
            return stored, self.executor, HEAD, BASE, reviewer_key
        return _preflight

    def _dispatch(self, store, *, author='non_claude', version=1, kind='formal',
                  reviewer=None, proc=None, dispatch_session=None, claude_runner=None):
        """Run the real dispatch with fake launchers; return (result, error)."""
        created, launched = [], []

        def _send(**kwargs):
            launched.append(kwargs)
            if dispatch_session is None:
                raise AssertionError('no Claude Reviewer session expected')
            return dispatch_session(**kwargs)

        def _claude(**kwargs):
            launched.append(kwargs)
            return claude_runner(**kwargs)

        def _run(*_args, **_kwargs):
            if proc is None:
                raise AssertionError('no Reviewer process expected')
            launched.append('process')
            return proc

        result = error = None
        with patch.object(review_dispatch, '_preflight', side_effect=self._preflight_for(author)), \
                self._policy_allows_reviewers(), \
                patch('llmtool.review_result.security_required',
                      return_value=(kind == 'security')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch, '_review_rules',
                             return_value=(_STUB_RULES_PREFIX, _STUB_RULES_SHA256)), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             side_effect=lambda name: self._role_for(
                                 'claude-reviewer' if name == 'reviewer' else name)), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=SimpleNamespace(root='/repo/reviewer')), \
                patch.object(review_dispatch.shutil, 'which', return_value='/fake/cli'), \
                patch.object(review_dispatch, '_security_diff_section',
                             new=((lambda *_a: '') if claude_runner is not None
                                  else review_dispatch._security_diff_section)), \
                patch.object(review_dispatch.developer_routes, 'role_timeout',
                             return_value=60), \
                patch.object(review_dispatch.subprocess, 'run', side_effect=_run):
            try:
                result = review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task=EXECUTOR,
                    pr_number=PR, version=version, kind=kind, reviewer=reviewer,
                    github_get=_no_rule_files_github_get(),
                    create_d6=lambda **kw: created.append(kw),
                    dispatch_session=_send,
                    claude_runner=_claude if claude_runner is not None else None,
                    bind_session=lambda **_: None,
                    prompt_renderer=lambda *_: 'prompt')
            except LLMToolError as exc:
                error = exc
        return result, error, created, launched

    def _quota_refusal_dispatch(self, store, **kwargs):
        proc = SimpleNamespace(
            returncode=1, stdout=b'', stderr=USAGE_LIMIT_MESSAGE.encode('utf-8'))
        _, error, created, _ = self._dispatch(store, proc=proc, **kwargs)
        self.assertIsNotNone(error)
        self.assertEqual(error.review_dispatch_code, _LAUNCH_REFUSED)
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]['reviewer_key'], 'codex-reviewer')
        claim = store.get(TASK)['review_dispatch_claim'][-1]
        self.assertEqual(claim['state'], 'UNKNOWN')
        self.assertEqual(claim['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
        return claim

    def test_codex_formal_and_security_quota_refusal_records_quota_fail(self):
        for kind, version in (('formal', 1), ('security', 91)):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as sub_dir:
                store = _make_store(Path(sub_dir) / 'store')
                self.assertFalse(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))
                # The implicit choice for a non-Claude author is codex-reviewer.
                claim = self._quota_refusal_dispatch(store, version=version, kind=kind)
                self.assertNotIn('failure_reason', claim)
                self.assertNotIn('5-hour', json.dumps(claim))
                observations = store.get_worker_observations()
                entry = observations['codex-reviewer']['quota']
                self.assertEqual(entry['status'], 'FAIL')
                self.assertNotIn('5-hour', json.dumps(observations))
                self.assertEqual(observations['claude-reviewer']['quota']['status'], 'UNKNOWN')
                self.assertTrue(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))
                with self._policy_allows_reviewers():
                    self.assertEqual(
                        worker_availability.quota_refusal(store, 'codex-reviewer'),
                        worker_availability.REFUSAL_CODE,
                    )

    def test_after_codex_quota_fail_non_claude_formal_selects_claude_reviewer(self):
        store = _make_store(Path(self.temp.name) / 'non_claude')
        self._quota_refusal_dispatch(store, version=1, kind='formal')
        self.assertTrue(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))
        self.assertFalse(worker_availability.fresh_quota_fail(store, 'claude-reviewer'))

        task = _author(store.get(TASK), 'non_claude')
        self.assertEqual(self._select(task, store, 'formal'), 'claude-reviewer')

        # #4203 1B: a Claude formal review runs once in the foreground.
        from test_claude_reviewer_synchronous_4203 import formal_answer
        result, error, created, launched = self._dispatch(
            store, version=2, kind='formal',
            claude_runner=lambda **kw: formal_answer(
                kw['task'], kw['head'], kw['version'], session=SESSION))
        self.assertIsNone(error)
        self.assertEqual(result['state'], 'COMPLETED')
        self.assertEqual(result['version'], 2)
        self.assertEqual([item['reviewer_key'] for item in created], ['claude-reviewer'])
        self.assertEqual(len(launched), 1)
        self.assertEqual(len(store.get(TASK)['review_dispatch_claim']), 2)

    def test_after_codex_quota_fail_claude_author_formal_refuses(self):
        store = _make_store(Path(self.temp.name) / 'claude_author')
        self._quota_refusal_dispatch(store, version=1, kind='formal')

        task = _author(store.get(TASK), 'claude')
        with self.assertRaises(LLMToolError) as raised:
            self._select(task, store, 'formal')
        self.assertEqual(raised.exception.review_dispatch_code,
                         worker_availability.REFUSAL_CODE)

        result, error, created, launched = self._dispatch(
            store, author='claude', version=2, kind='formal',
            dispatch_session=lambda **_: SESSION)
        self.assertIsNone(result)
        self.assertEqual(error.review_dispatch_code, worker_availability.REFUSAL_CODE)
        self.assertEqual(created, [])
        self.assertEqual(launched, [])
        self.assertEqual(len(store.get(TASK)['review_dispatch_claim']), 1)

    def test_after_codex_quota_fail_security_selects_claude_reviewer(self):
        store = _make_store(Path(self.temp.name) / 'security_choice')
        self._quota_refusal_dispatch(store, version=91, kind='security')
        task = _author(store.get(TASK), 'non_claude')
        self.assertEqual(self._select(task, store, 'security'), 'claude-reviewer')

        # A Claude author has no other family to turn to, so it waits.
        result, error, created, launched = self._dispatch(
            store, author='claude', version=92, kind='security')
        self.assertIsNone(result)
        self.assertEqual(error.review_dispatch_code, worker_availability.REFUSAL_CODE)
        self.assertEqual((created, launched), ([], []))
        self.assertEqual(len(store.get(TASK)['review_dispatch_claim']), 1)

    def test_codex_other_unknown_reasons_record_nothing(self):
        cases = (
            ('login_refused',
             SimpleNamespace(returncode=1, stdout=b'',
                             stderr=b'Not logged in. Please run /login'),
             'LOGIN_REFUSED'),
            ('reviewer_not_started',
             SimpleNamespace(returncode=127, stdout=b'', stderr=b'command not found'),
             'REVIEWER_NOT_STARTED'),
            ('cause_not_established',
             SimpleNamespace(returncode=2, stdout=b'', stderr=b'connection reset'),
             'CAUSE_NOT_ESTABLISHED'),
        )
        for name, proc, expected in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as sub_dir:
                store = _make_store(Path(sub_dir) / 'other_reason')
                _, error, created, _ = self._dispatch(store, proc=proc)
                self.assertEqual(error.review_dispatch_code, _LAUNCH_REFUSED)
                self.assertEqual(created[0]['reviewer_key'], 'codex-reviewer')
                claim = store.get(TASK)['review_dispatch_claim'][-1]
                self.assertEqual(claim['state'], 'UNKNOWN')
                self.assertEqual(claim['unknown_reason'], expected)
                self._assert_no_reviewer_quota(store)

    def test_quota_refusal_at_another_worker_key_records_nothing(self):
        # A real dispatch to agy-reviewer refused by the usage limit.
        store = _make_store(Path(self.temp.name) / 'other_worker')
        proc = SimpleNamespace(
            returncode=1, stdout=b'', stderr=USAGE_LIMIT_MESSAGE.encode('utf-8'))
        _, error, created, _ = self._dispatch(store, reviewer='agy-reviewer', proc=proc)
        self.assertEqual(error.review_dispatch_code, _LAUNCH_REFUSED)
        self.assertEqual(created[0]['reviewer_key'], 'agy-reviewer')
        claim = store.get(TASK)['review_dispatch_claim'][-1]
        self.assertEqual(claim['state'], 'UNKNOWN')
        self.assertEqual(claim['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
        self._assert_no_reviewer_quota(store)

        # The observation itself writes nothing for any other worker key.
        for worker in ('agy-reviewer', 'codex-developer', 'codex', 'codex-debug',
                       'Codex-Reviewer', None):
            with self.subTest(worker=worker):
                self.assertIsNone(worker_availability.observe_reviewer(
                    store, worker, task_id=TASK, reviewer_task=REVIEWER,
                    reason='QUOTA_OR_USAGE_LIMIT'))
        self._assert_no_reviewer_quota(store)
        self.assertEqual(
            store.get_worker_observations()['codex-developer']['quota']['status'], 'UNKNOWN')

    def _assert_no_reviewer_quota(self, store):
        """No Reviewer quota observation exists; agy-reviewer has no store key."""
        observations = store.get_worker_observations()
        self.assertNotIn('agy-reviewer', observations)
        for worker in ('codex-reviewer', 'claude-reviewer'):
            self.assertEqual(observations[worker]['quota']['status'], 'UNKNOWN')
            self.assertFalse(worker_availability.fresh_quota_fail(store, worker))
        self.assertFalse(worker_availability.fresh_quota_fail(store, 'agy-reviewer'))

    def test_store_accepts_codex_reviewer_and_refuses_unknown_worker_key(self):
        store = _make_store(Path(self.temp.name) / 'store_keys')
        self.assertIn('codex-reviewer', task_store.WORKER_KEYS)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        valid = dict(layer='quota', status='FAIL',
                     observed_at=worker_availability._stamp(now - timedelta(seconds=1)),
                     fresh_until=worker_availability._stamp(now + timedelta(minutes=30)),
                     source='LOCAL_OBSERVATION',
                     evidence_sha256=hashlib.sha256(b'bounded local evidence').hexdigest())
        view = store.record_worker_observation(worker_key='codex-reviewer', **valid)
        self.assertEqual(view['codex-reviewer']['quota']['status'], 'FAIL')
        self.assertTrue(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))
        for worker in ('agy-reviewer', 'unknown-worker', 'Codex-Reviewer'):
            with self.subTest(worker=worker):
                with self.assertRaises(LLMToolError) as raised:
                    store.record_worker_observation(worker_key=worker, **valid)
                self.assertIn('WORKER_AVAILABILITY_INVALID', str(raised.exception))
        observations = store.get_worker_observations()
        self.assertNotIn('agy-reviewer', observations)
        self.assertNotIn('unknown-worker', observations)
        self.assertEqual(observations['claude-reviewer']['quota']['status'], 'UNKNOWN')

    def test_codex_reviewer_freshness_30m_and_stated_reset(self):
        now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)

        store = _make_store(Path(self.temp.name) / 'default_30m')
        result = worker_availability.observe_reviewer(
            store, 'codex-reviewer', task_id=TASK, reviewer_task=REVIEWER,
            reason='QUOTA_OR_USAGE_LIMIT', now=now)
        self.assertEqual(result, worker_availability.QUOTA_EXHAUSTED)
        entry = store.get_worker_observations()['codex-reviewer']['quota']
        self.assertEqual(entry['status'], 'FAIL')
        self.assertEqual(entry['fresh_until'],
                         worker_availability._stamp(now + worker_availability.FRESH_FOR))
        self.assertTrue(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))

        expired = now - timedelta(minutes=31)
        worker_availability.observe_reviewer(
            store, 'codex-reviewer', task_id=TASK, reviewer_task=REVIEWER,
            reason='QUOTA_OR_USAGE_LIMIT', now=expired)
        self.assertFalse(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))

        store = _make_store(Path(self.temp.name) / 'stated_reset')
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
        self.assertFalse(worker_availability.fresh_quota_fail(store, 'codex-reviewer'))


if __name__ == '__main__':
    unittest.main()
