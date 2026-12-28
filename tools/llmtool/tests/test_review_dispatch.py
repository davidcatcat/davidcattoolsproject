import hashlib
import json
import io
import os
from contextlib import ExitStack, redirect_stderr
from pathlib import Path
import stat
import subprocess
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from test_claude_reviewer_synchronous_4203 import formal_answer

from llmtool import cli, review_dispatch, review_result, task_store, task_submission_cli
from llmtool.config import user_config_path
from llmtool.developer_routes import load_route_config
from llmtool.errors import LLMToolError


TASK = 'a' * 32
HEAD = 'b' * 40
# #1502 WP-E R1: the roles registry's listed Reviewer models (the only ones
# the shared check admits).
_ROLES = load_route_config()['roles']
CODEX_REVIEW_MODEL = _ROLES['codex-reviewer']['allowed_models'][0]
CLAUDE_REVIEW_MODEL = _ROLES['claude-reviewer']['allowed_models'][0]
# What the fake screen returns in refusal-flow tests.
SCREENED_EXCERPT = 'screened reply excerpt'


def _runtime_parts(*pieces):
    return ''.join(pieces)


def _no_rule_files_github_get(*, pr_number=42, head=HEAD):
    def _get(path):
        if path == f'pulls/{pr_number}':
            return {'number': pr_number, 'head': {'sha': head}, 'base': {'sha': 'd' * 40}}
        if path == f'pulls/{pr_number}/files?per_page=100':
            return [{'filename': 'README.md'}]
        raise AssertionError(f'unexpected github_get path: {path}')
    return _get


import review_trust_fixture
import worker_policy_fixture


_MODULE_PATCHES = []
_MODULE_POSTS = []


def _offline_comment_list(_pr_number):
    raise AssertionError('a test reached the GitHub comment list')


def _offline_comment_post(_root, _pr_number, _body):
    raise AssertionError('a test reached the GitHub comment post')


#1502 WP-F: the Reviewer rule step reads main from GitHub and Git. Tests here
# get this fixed prefix instead; tests/test_review_dispatch_cards.py covers it.
_STUB_RULES_PREFIX = 'RULES stub for review dispatch tests\nRULES_END\n\n'
_STUB_RULES_SHA256 = hashlib.sha256(_STUB_RULES_PREFIX.encode('utf-8')).hexdigest()


def _stub_review_rules(_repo_root):
    return _STUB_RULES_PREFIX, _STUB_RULES_SHA256


def setUpModule():
    review_dispatch.github_identity.set_test_login_seam('fixture-owner', 'fixture-ai')
    unittest.addModuleCleanup(review_dispatch.github_identity.clear_test_login_seam)
    review_trust_fixture.start_module()
    # #1705: verdict-post receipts go to a module temp directory, and no test
    # here may reach GitHub; tests that post inject their own list and post.
    posts = tempfile.TemporaryDirectory()
    _MODULE_POSTS.append(posts)
    post_dir = Path(posts.name).resolve() / 'posts'
    for name, value in (
            ('_verdict_post_dir', lambda _store: review_dispatch._private_post_dir(post_dir)),
            ('_list_issue_comments', _offline_comment_list),
            ('_create_issue_comment', _offline_comment_post),
            ('_review_rules', _stub_review_rules)):
        patcher = patch.object(review_dispatch, name, value)
        patcher.start()
        _MODULE_PATCHES.append(patcher)


def tearDownModule():
    while _MODULE_PATCHES:
        _MODULE_PATCHES.pop().stop()
    while _MODULE_POSTS:
        _MODULE_POSTS.pop().cleanup()
    review_trust_fixture.stop_module()


class DurableFakeStore:
    """Small file-backed TaskStore seam for restart/idempotence tests."""
    def __init__(self, path):
        self.path = Path(path)
        self.data = (json.loads(self.path.read_text()) if self.path.exists() else
                     {'record_sha256': 'c' * 64})

    def get(self, task_id):
        assert task_id == TASK
        return dict(self.data)

    def compare_and_update(self, task_id, *, expected, **changes):
        assert task_id == TASK
        if any(self.data.get(key) != value for key, value in expected.items()):
            raise RuntimeError('conflict')
        self.data.update(changes)
        self.path.write_text(json.dumps(self.data))
        return dict(self.data)


class ReviewDispatchTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        self.temp = tempfile.TemporaryDirectory()
        self.store = DurableFakeStore(Path(self.temp.name) / 'task.json')
        self.store.data.update(task_id=TASK, run_id='c' * 32,
                               task_binding={'contract_digest': 'd' * 64})
        for p in (patch.object(review_dispatch, '_security_diff_section', return_value='diff'),
                  patch.object(review_dispatch.task_completion, 'read_d6_registration',
                               return_value=SimpleNamespace(root='/repo/reviewer'))):
            p.start()
            self.addCleanup(p.stop)
        self.executor = SimpleNamespace(root='/repo/worktree', common_dir='/repo/.git')
        self.preflight = (TASK, self.executor, HEAD, 'd' * 40, 'claude-reviewer')
        self.created, self.sent, self.bound = [], [], []
        self.real_resolve_role = review_dispatch.role_config.resolve_role
        self.reviewer_role_patch = patch.object(
            review_dispatch.role_config, 'resolve_role',
            side_effect=lambda role: (
                {'config_dir': '/private/test-reviewer-account', 'source': 'roles'}
                if role == 'reviewer' else self.real_resolve_role(role)))
        self.reviewer_role_patch.start()
        self.addCleanup(self.reviewer_role_patch.stop)

    def tearDown(self):
        self.temp.cleanup()

    def test_reviewer_family_and_policy_matrix(self):
        # company-gw-agent: a stored record with the retired id reads as
        # gw-agent (#1502 WP-E).
        families = ('codex', 'claude', 'opencode', 'agy', 'company-gw',
                    'company-gw-agent', 'gw-agent')
        for family in families:
            for reviewer in ('claude-reviewer', 'codex-reviewer'):
                with self.subTest(family=family, reviewer=reviewer):
                    developer = {'provider_profile': family}
                    if family == 'agy':
                        developer['model'] = 'gemini-2.5-pro'
                    task = {'task_id': TASK, 'developer': developer}
                    reviewer_family = reviewer.removesuffix('-reviewer')
                    if reviewer_family == family:
                        for allowed in (True, False):
                            with patch.object(
                                    review_dispatch.worker_dispatch, 'evaluate',
                                    return_value=SimpleNamespace(
                                        allowed=allowed, reason_code='PAUSED')) as evaluate:
                                with self.assertRaises(LLMToolError) as raised:
                                    review_dispatch._select_reviewer(task, reviewer)
                            self.assertEqual(raised.exception.review_dispatch_code,
                                             'REVIEWER_SAME_FAMILY')
                            evaluate.assert_not_called()
                    else:
                        with patch.object(
                                review_dispatch.worker_dispatch, 'evaluate',
                                return_value=SimpleNamespace(allowed=True)) as evaluate:
                            self.assertEqual(review_dispatch._select_reviewer(task, reviewer),
                                             reviewer)
                        evaluate.assert_called_once_with(reviewer, None, TASK)

                        with patch.object(
                                review_dispatch.worker_dispatch, 'evaluate',
                                return_value=SimpleNamespace(
                                    allowed=False, reason_code='PAUSED')), \
                                patch.object(review_dispatch.task_completion,
                                             'read_d6_registration') as read_d6:
                            with self.assertRaises(LLMToolError) as raised:
                                review_dispatch._preflight(
                                    self.store, TASK, 'executor-d6', 42, 1,
                                    task=task, reviewer=reviewer)
                        self.assertEqual(raised.exception.review_dispatch_code,
                                         'REVIEWER_NOT_ALLOWED')
                        read_d6.assert_not_called()

            with self.subTest(family=family, reviewer='default'):
                # #289: the shipped order prefers codex-reviewer; a codex-family
                # author skips it and gets claude-reviewer instead. #3572: the
                # shipped policy maps the gw-agent route to codex-reviewer.
                expected = ('claude-reviewer'
                            if family == 'codex'
                            else 'codex-reviewer')
                with patch.object(
                        review_dispatch.worker_dispatch, 'evaluate',
                        return_value=SimpleNamespace(allowed=True)):
                    self.assertEqual(review_dispatch._select_reviewer(task), expected)

    def test_agy_reviewer_selection_uses_model_family_and_fails_closed(self):
        for model, expected in (
                ('claude-sonnet-5-5-medium', 'codex-reviewer'),
                ('gemini-2.5-pro', 'codex-reviewer')):
            task = {'task_id': TASK, 'developer': {
                'provider_profile': 'agy', 'model': model}}
            with self.subTest(model=model), patch.object(
                    review_dispatch.worker_dispatch, 'evaluate',
                    return_value=SimpleNamespace(allowed=True)) as evaluate:
                self.assertEqual(review_dispatch._select_reviewer(task), expected)
                if model.startswith('claude-'):
                    with self.assertRaises(LLMToolError) as raised:
                        review_dispatch._select_reviewer(task, 'claude-reviewer')
                    self.assertEqual(raised.exception.review_dispatch_code,
                                     'REVIEWER_SAME_FAMILY')
                    evaluate.assert_called_once()
                else:
                    for reviewer in ('claude-reviewer', 'codex-reviewer'):
                        self.assertEqual(review_dispatch._select_reviewer(
                            task, reviewer), reviewer)
                    self.assertEqual(evaluate.call_count, 3)
        for developer in (
                {'provider_profile': 'agy'},
                {'provider_profile': 'agy', 'model': 'other-model'}):
            with self.subTest(developer=developer), patch.object(
                    review_dispatch.worker_dispatch, 'evaluate') as evaluate:
                with self.assertRaises(LLMToolError) as raised:
                    review_dispatch._select_reviewer(
                        {'task_id': TASK, 'developer': developer})
                self.assertEqual(raised.exception.review_dispatch_code,
                                 'REVIEWER_FAMILY_UNSUPPORTED')
                evaluate.assert_not_called()

    def test_unknown_reviewer_key_is_refused_before_the_gate(self):
        # #785 D6-WP1: only claude-reviewer or codex-reviewer may be requested.
        task = {'task_id': TASK, 'developer': {'provider_profile': 'gw-agent'}}
        for reviewer in ('gemini-reviewer', 'Claude-Reviewer', ''):
            with self.subTest(reviewer=reviewer), patch.object(
                    review_dispatch.worker_dispatch, 'evaluate') as evaluate:
                with self.assertRaises(LLMToolError) as raised:
                    review_dispatch._select_reviewer(task, reviewer)
                self.assertEqual(raised.exception.review_dispatch_code, 'REVIEWER_INVALID')
                evaluate.assert_not_called()

    def test_review_result_drops_claude_verdict_for_agy_claude_model(self):
        task = {'task_id': TASK, 'run_id': 'c' * 32,
                'task_binding': {'contract_digest': 'd' * 64}}
        body = (
            '<!-- activity: type=review_verdict actor=Claude target=PM status=PASS -->\n'
            f'Verdict: PASS | Version: v1 | HEAD: {HEAD}\n'
            'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n'
            f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={task["run_id"]} '
            f'contract={task["task_binding"]["contract_digest"]} head={HEAD}')
        comment = {'id': 1, 'body': body, 'created_at': '2026-10-21T10:00:00Z'}
        for model, expected in (
                ('claude-sonnet-5-5-medium', None),
                ('gemini-2.5-pro', 'REVIEW_PASS'),
                ('unknown-model', 'REVIEW_FAIL')):
            task['developer'] = {'provider_profile': 'agy', 'model': model}
            with self.subTest(model=model):
                result = review_result._comment_verdict(
                    comment, head=HEAD, version=1, task=task)
                self.assertEqual(None if result is None else result[2], expected)

    def invoke(self, *, create=None, preflight=None, policy=True, codex_runner=None,
               agy_runner=None, reviewer_role=None):
        create = create or (lambda **kw: self.created.append(kw))
        def send(**kw):
            self.sent.append(kw)
            return formal_answer(**kw)

        bind = lambda **kw: self.bound.append(kw)
        gate = SimpleNamespace(allowed=policy, reason_code='PAUSED')
        selected = preflight[0] if type(preflight) is list else self.preflight
        existing = self.store.get(TASK).get('review_dispatch_claim', [])
        creates_claim = not any(
            type(claim) is dict and
            claim.get('executor_task') == 'executor-d6' and
            claim.get('pr') == 42 and claim.get('head_sha') == selected[2] and
            claim.get('version') == 1
            for claim in existing)
        selected_role = ('reviewer' if selected[4] == 'claude-reviewer'
                         else selected[4])

        def resolve_test_role(role):
            if reviewer_role is not None and role == selected_role:
                return reviewer_role
            if role == 'reviewer':
                return {'config_dir': '/private/test-reviewer-account', 'source': 'roles'}
            return self.real_resolve_role(role)

        with patch.object(review_dispatch, '_preflight', side_effect=preflight or [self.preflight, self.preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate', return_value=gate), \
                patch.object(review_dispatch, '_resolve_github_login', return_value='reviewer-user'), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             side_effect=resolve_test_role) as resolve_role:
            result = review_dispatch.dispatch_review(
                store=self.store, task_id=TASK, executor_task='executor-d6',
                pr_number=42, version=1, github_get=_no_rule_files_github_get(head=selected[2]),
                create_d6=create, claude_runner=send,
                bind_session=bind, prompt_renderer=lambda *_: 'bound prompt',
                codex_runner=codex_runner, agy_runner=agy_runner)
            if creates_claim:
                resolve_role.assert_called_once_with(
                    'reviewer' if selected[4] == 'claude-reviewer' else selected[4])
            else:
                resolve_role.assert_not_called()
            return result

    def test_builtin_reviewer_role_is_refused_without_claim_or_dispatch(self):
        with self.assertRaises(LLMToolError) as raised:
            self.invoke(reviewer_role={'config_dir': None, 'source': 'builtin'})
        self.assertEqual(raised.exception.review_dispatch_code,
                         'REVIEWER_ACCOUNT_UNCONFIGURED')
        self.assertNotIn('review_dispatch_claim', self.store.get(TASK))
        self.assertEqual(self.created, [])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.bound, [])

    def test_reviewer_role_account_overrides_inherited_claude_config_dir(self):
        account = '/private/reviewer-account'
        role = {'config_dir': account, 'source': 'roles'}
        with patch.dict(review_dispatch.os.environ, {
                'CLAUDE_CONFIG_DIR': '/private/inherited-account',
                'LLMTOOL_ROLE_PM_ACCOUNT': 'other'}):
            result = self.invoke(reviewer_role=role)
        self.assertEqual(result['account_mode'], 'ROLES')
        self.assertEqual(self.sent[0]['config_dir'], account)

    def test_reviewer_explicit_role_override_is_recorded_and_passed(self):
        account = '/private/explicit-reviewer-account'
        result = self.invoke(reviewer_role={
            'config_dir': account, 'source': 'env'})
        self.assertEqual(result['account_mode'], 'EXPLICIT')
        self.assertEqual(self.sent[0]['config_dir'], account)

    def assert_refused_without_side_effects(self):
        self.assertNotIn('review_dispatch_claim', self.store.get(TASK))
        self.assertEqual(self.created, [])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.bound, [])

    def test_claude_reviewer_refuses_a_non_claude_resolved_provider(self):
        # #1777 (CWE-863): whichever layer resolved it, a Codex account
        # directory is never passed to the Claude Reviewer as CLAUDE_CONFIG_DIR.
        for source in ('roles', 'env', 'cli'):
            with self.subTest(source=source):
                with self.assertRaises(LLMToolError) as raised:
                    self.invoke(reviewer_role={
                        'provider': 'codex', 'account': 'codex-account',
                        'config_dir': '/private/codex-review-account', 'source': source})
                self.assertEqual(raised.exception.review_dispatch_code,
                                 'REVIEWER_PROVIDER_MISMATCH')
                self.assertNotIn('/private/codex-review-account', str(raised.exception))
                self.assert_refused_without_side_effects()

    def test_claude_reviewer_accepts_a_resolved_claude_provider(self):
        account = '/private/claude-review-account'
        result = self.invoke(reviewer_role={
            'provider': 'claude', 'account': 'claude-account', 'config_dir': account,
            'source': 'roles'})
        self.assertEqual(result['account_mode'], 'ROLES')
        self.assertEqual(self.sent[0]['config_dir'], account)
        self.assertEqual(self.store.get(TASK)['review_dispatch_claim'][0]['account'],
                         'claude-account')

    def test_preflight_version_range_checked_per_kind(self):
        executor = SimpleNamespace(
            result_sha=HEAD, root='/repo/worktree', common_dir='/repo/.git', branch='task')
        snapshot = SimpleNamespace(
            head=HEAD, root='/repo/worktree', common_dir='/repo/.git', branch='task',
            clean=True)
        task = {
            'task_id': TASK, 'run_id': 'c' * 32,
            'task_binding': {'contract_digest': 'd' * 64},
            'developer': {'provider_profile': 'codex'},
            'completion': {'executor_task_id': 'executor-d6',
                           'evidence': {'common_dir': '/repo/.git'}},
        }
        pull = {'number': 42, 'head': {'sha': HEAD}, 'base': {'sha': 'c' * 40}}
        with patch.object(review_dispatch.task_completion, 'validate_task_binding'), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=executor), \
                patch.object(review_dispatch.task_completion, 'collect_git_snapshot',
                             return_value=snapshot), \
                patch.object(review_dispatch.task_completion, '_github_get',
                             return_value=pull), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True)):
            # Formal kind accepts 1..90
            for v in (1, 45, 90):
                with self.subTest(kind='formal', version=v):
                    res = review_dispatch._preflight(
                        self.store, TASK, 'executor-d6', 42, v, task=task, kind='formal')
                    self.assertEqual(res[4], 'claude-reviewer')

            # Formal kind refuses < 1 or > 90
            for v in (0, -1, 91, 92, 100, 9999, 10000):
                with self.subTest(kind='formal', invalid_version=v), \
                        self.assertRaises(LLMToolError) as caught:
                    review_dispatch._preflight(
                        self.store, TASK, 'executor-d6', 42, v, task=task, kind='formal')
                self.assertEqual(caught.exception.review_dispatch_code,
                                 'REVIEW_VERSION_RANGE_INVALID')

            # Security kind accepts 91..9999 (requires non-Codex author for codex-reviewer)
            sec_task = dict(task, developer={'provider_profile': 'claude'})
            for v in (91, 100, 9999):
                with self.subTest(kind='security', version=v):
                    res = review_dispatch._preflight(
                        self.store, TASK, 'executor-d6', 42, v, task=sec_task, kind='security')
                    self.assertEqual(res[4], 'codex-reviewer')

            # Security kind refuses < 91 or > 9999
            for v in (0, 1, 90, 10000):
                with self.subTest(kind='security', invalid_version=v), \
                        self.assertRaises(LLMToolError) as caught:
                    review_dispatch._preflight(
                        self.store, TASK, 'executor-d6', 42, v, task=sec_task, kind='security')
                self.assertEqual(caught.exception.review_dispatch_code,
                                 'REVIEW_VERSION_RANGE_INVALID')

            # Unknown kind refuses
            with self.assertRaises(LLMToolError) as caught:
                review_dispatch._preflight(
                    self.store, TASK, 'executor-d6', 42, 1, task=task, kind='other')
            self.assertEqual(caught.exception.review_dispatch_code,
                             'REVIEW_VERSION_RANGE_INVALID')

            # Non-int or boolean version refuses REVIEW_PROMPT_BINDING_MISSING
            for v in (True, False, '1', 1.5, None):
                with self.subTest(bad_type=v), self.assertRaises(LLMToolError) as caught:
                    review_dispatch._preflight(
                        self.store, TASK, 'executor-d6', 42, v, task=task, kind='formal')
                self.assertEqual(caught.exception.review_dispatch_code,
                                 'REVIEW_PROMPT_BINDING_MISSING')

    def test_dispatch_review_prior_claim_kind_mismatch_and_legacy_unkinded_fails_closed(self):
        # 1. Existing claim has review_kind='security', dispatch asks for 'formal'
        self.store.data['review_dispatch_claim'] = [{
            'executor_task': 'executor-d6', 'pr': 42, 'head_sha': HEAD,
            'version': 1, 'state': 'CLAIMED', 'reviewer_task': 'reviewer-sec',
            'native_session_id': None, 'account_mode': 'ROLES',
            'review_kind': 'security',
            'claimed_at': '2026-10-27T00:00:00Z', 'updated_at': '2026-10-27T00:00:00Z',
        }]
        with self.assertRaises(LLMToolError) as caught:
            self.invoke()
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_DISPATCH_CLAIM_MISMATCH')

        # 2. Existing claim has review_kind='formal', dispatch asks for 'security':
        # fails closed on the kind mismatch and leaves the stored claim intact.
        self.store.data['review_dispatch_claim'] = [{
            'executor_task': 'executor-d6', 'pr': 42, 'head_sha': HEAD,
            'version': 91, 'state': 'CLAIMED', 'reviewer_task': 'reviewer-f',
            'native_session_id': None, 'account_mode': 'ROLES',
            'review_kind': 'formal',
            'claimed_at': '2026-10-27T00:00:00Z', 'updated_at': '2026-10-27T00:00:00Z',
        }]
        before = json.loads(json.dumps(self.store.data['review_dispatch_claim']))
        gate = SimpleNamespace(allowed=True, reason_code='ALLOWED')
        with patch.object(review_dispatch, '_preflight',
                          return_value=(TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer')), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate', return_value=gate), \
                self.assertRaises(LLMToolError) as caught:
            review_dispatch.dispatch_review(
                store=self.store, task_id=TASK, executor_task='executor-d6',
                pr_number=42, version=91, kind='security')
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_DISPATCH_CLAIM_MISMATCH')
        self.assertEqual(self.store.data['review_dispatch_claim'], before)

        # 3. Existing claim is legacy unkinded at version >= 91: both formal
        # and security dispatches fail closed on the unknown prior kind.
        self.store.data['review_dispatch_claim'] = [{
            'executor_task': 'executor-d6', 'pr': 42, 'head_sha': HEAD,
            'version': 91, 'state': 'CLAIMED', 'reviewer_task': 'reviewer-old',
            'native_session_id': None, 'account_mode': 'CODEX_CLI',
            'claimed_at': '2026-10-27T00:00:00Z', 'updated_at': '2026-10-27T00:00:00Z',
        }]
        for kind, code in (('formal', 'REVIEW_DISPATCH_CLAIM_MISMATCH'),
                           ('security', 'REVIEW_DISPATCH_CLAIM_MISMATCH')):
            with self.subTest(kind=kind), \
                    patch.object(review_dispatch, '_preflight',
                                 return_value=(TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer')), \
                    patch.object(review_dispatch.worker_dispatch, 'evaluate', return_value=gate), \
                    self.assertRaises(LLMToolError) as caught:
                review_dispatch.dispatch_review(
                    store=self.store, task_id=TASK, executor_task='executor-d6',
                    pr_number=42, version=91, kind=kind)
            self.assertEqual(caught.exception.review_dispatch_code, code)
            self.assertEqual(self.store.data['review_dispatch_claim'][0]['state'], 'CLAIMED')

    def test_dispatch_review_next_version_arithmetic_is_kind_aware(self):
        other_head = 'c' * 40
        # Stored claims on another head: formal v1 and security v91
        self.store.data['review_dispatch_claim'] = [
            {
                'executor_task': 'executor-d6', 'pr': 42, 'head_sha': other_head,
                'version': 1, 'state': 'COMPLETED', 'reviewer_task': 'reviewer-1',
                'native_session_id': 'sess-1', 'account_mode': 'ROLES',
                'review_kind': 'formal',
                'claimed_at': '2026-10-27T00:00:00Z', 'updated_at': '2026-10-27T00:00:00Z',
            },
            {
                'executor_task': 'executor-d6', 'pr': 42, 'head_sha': other_head,
                'version': 91, 'state': 'COMPLETED', 'reviewer_task': 'reviewer-91',
                'native_session_id': 'sess-91', 'account_mode': 'CODEX_CLI',
                'review_kind': 'security',
                'claimed_at': '2026-10-27T00:00:00Z', 'updated_at': '2026-10-27T00:00:00Z',
            },
        ]
        gate = SimpleNamespace(allowed=True, reason_code='ALLOWED')
        # Re-dispatching version 1 for formal: next version is max(formal) + 1 = 2 (not 92!)
        with patch.object(review_dispatch, '_preflight',
                          return_value=(TASK, self.executor, HEAD, 'd' * 40, 'claude-reviewer')), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate', return_value=gate), \
                self.assertRaises(LLMToolError) as caught:
            review_dispatch.dispatch_review(
                store=self.store, task_id=TASK, executor_task='executor-d6',
                pr_number=42, version=1, kind='formal')
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_DISPATCH_VERSION_USED')
        self.assertIn('use version 2.', str(caught.exception))

        # Re-dispatching version 91 for security: next version is max(security) + 1 = 92
        before = json.loads(json.dumps(self.store.data['review_dispatch_claim']))
        with patch.object(review_dispatch, '_preflight',
                          return_value=(TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer')), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate', return_value=gate), \
                self.assertRaises(LLMToolError) as caught:
            review_dispatch.dispatch_review(
                store=self.store, task_id=TASK, executor_task='executor-d6',
                pr_number=42, version=91, kind='security')
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_DISPATCH_VERSION_USED')
        self.assertIn('use version 92.', str(caught.exception))
        self.assertEqual(self.store.data['review_dispatch_claim'], before)

    def test_unsupported_kind_dispatch_is_refused_before_any_read_preflight_claim_d6_or_session(self):
        # #3628: dispatch_review accepts only 'formal', 'security', or None
        # (which selects from the version). Any other explicit kind is refused
        # with one stable code before the store is read and before any side
        # effect.
        self.store.data.update({
            'developer': {'provider_profile': 'claude'},
            'run_id': 'c' * 32,
            'task_binding': {'contract_digest': 'd' * 64},
        })
        self.store.path.write_text(json.dumps(self.store.data))
        before = self.store.path.read_text()
        calls = []

        class SpyStore:
            def __init__(self, inner):
                self.inner = inner

            def __getattr__(self, name):
                calls.append(name)
                return getattr(self.inner, name)

        def record(name):
            return lambda *args, **kwargs: calls.append(name)

        for kind in ('invalid_kind', '', 'FORMAL', 'SECURITY', 1):
            with self.subTest(kind=kind):
                calls.clear()
                with patch.object(review_dispatch, '_preflight',
                                  side_effect=record('_preflight')), \
                        patch.object(review_dispatch.worker_dispatch, 'evaluate',
                                     side_effect=record('evaluate')), \
                        patch.object(review_dispatch, '_resolve_github_login',
                                     side_effect=record('_resolve_github_login')), \
                        self.assertRaises(LLMToolError) as caught:
                    review_dispatch.dispatch_review(
                        store=SpyStore(self.store), task_id=TASK,
                        executor_task='executor-d6', pr_number=42, version=91,
                        kind=kind, create_d6=record('create_d6'),
                        dispatch_session=record('dispatch_session'),
                        bind_session=record('bind_session'),
                        prompt_renderer=record('prompt_renderer'),
                        codex_runner=record('codex_runner'))
                self.assertEqual(caught.exception.review_dispatch_code,
                                 'REVIEW_KIND_UNSUPPORTED')
                self.assertEqual(calls, [])
                self.assertEqual(self.store.path.read_text(), before)
                self.assertNotIn('review_dispatch_claim', self.store.get(TASK))

    def test_kind_and_version_range_refusal_happens_before_claim_or_d6_written(self):
        task_data = {
            'task_id': TASK,
            'developer': {'provider_profile': 'claude'},
            'run_id': 'c' * 32,
            'task_binding': {'contract_digest': 'd' * 64},
            'completion': {'executor_task_id': 'executor-d6',
                           'evidence': {'common_dir': '/repo/.git'}},
            'record_sha256': 'c' * 64,
        }
        self.store.data.update(task_data)
        self.store.path.write_text(json.dumps(self.store.data))
        # A formal dispatch outside 1..90 is refused on its range; a security
        # dispatch outside 91..9999 is refused on its range; any other kind is
        # refused on the kind itself.
        cases = [
            ('formal', 91, 'REVIEW_VERSION_RANGE_INVALID'),
            ('formal', 0, 'REVIEW_VERSION_RANGE_INVALID'),
            ('formal', 92, 'REVIEW_VERSION_RANGE_INVALID'),
            ('security', 1, 'REVIEW_VERSION_RANGE_INVALID'),
            ('security', 90, 'REVIEW_VERSION_RANGE_INVALID'),
            ('security', 10000, 'REVIEW_VERSION_RANGE_INVALID'),
            ('invalid_kind', 1, 'REVIEW_KIND_UNSUPPORTED'),
        ]
        executor = SimpleNamespace(
            result_sha=HEAD, root='/repo/worktree', common_dir='/repo/.git', branch='task')
        snapshot = SimpleNamespace(
            head=HEAD, root='/repo/worktree', common_dir='/repo/.git', branch='task',
            clean=True)
        pull = {'number': 42, 'head': {'sha': HEAD}, 'base': {'sha': 'c' * 40}}

        for kind, v, code in cases:
            with self.subTest(kind=kind, version=v):
                test_store = DurableFakeStore(self.store.path)
                created_d6 = []
                with patch.object(review_dispatch.task_completion, 'validate_task_binding'), \
                        patch.object(review_dispatch.task_completion, 'read_d6_registration',
                                     return_value=executor), \
                        patch.object(review_dispatch.task_completion, 'collect_git_snapshot',
                                     return_value=snapshot), \
                        patch.object(review_dispatch.task_completion, '_github_get',
                                     return_value=pull), \
                        patch.object(review_dispatch.worker_dispatch, 'evaluate',
                                     return_value=SimpleNamespace(allowed=True)), \
                        self.assertRaises(LLMToolError) as caught:
                    review_dispatch.dispatch_review(
                        store=test_store, task_id=TASK, executor_task='executor-d6',
                        pr_number=42, version=v, kind=kind, reviewer='codex-reviewer',
                        create_d6=lambda **kw: created_d6.append(kw))
                self.assertEqual(caught.exception.review_dispatch_code, code)
                self.assertEqual(len(created_d6), 0)
                self.assertNotIn('review_dispatch_claim', test_store.get(TASK))

    def test_legacy_alias_naming_a_codex_account_is_refused_before_any_claim(self):
        # The real resolver on a temporary home: the Owner-style legacy
        # 'reviewer' entry names a Codex account, so dispatch stops at resolve.
        root = Path(self.temp.name)
        home = root / 'home'
        account = root / 'codex-account'
        account.mkdir(mode=0o700)
        account.chmod(0o700)
        config = user_config_path(home)
        config.parent.mkdir(parents=True)
        config.write_text(yaml.safe_dump({
            'accounts': {'codex-work': {'kind': 'codex', 'config_dir': str(account)}},
            'roles': {'reviewer': {'account': 'codex-work'}}}), encoding='utf-8')
        real = self.real_resolve_role
        with patch.object(review_dispatch, '_preflight',
                          side_effect=[self.preflight, self.preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             side_effect=lambda role: real(role, environ={}, home=home)):
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch.dispatch_review(
                    store=self.store, task_id=TASK, executor_task='executor-d6',
                    pr_number=42, version=1, github_get=_no_rule_files_github_get(),
                    create_d6=lambda **kw: self.created.append(kw),
                    dispatch_session=lambda **kw: (self.sent.append(kw) or 'native-session'),
                    bind_session=lambda **kw: self.bound.append(kw),
                    prompt_renderer=lambda *_: 'bound prompt')
        self.assertEqual(raised.exception.role_config_code, 'ROLE_ALIAS_PROVIDER_MISMATCH')
        self.assertNotIn(str(account), str(raised.exception))
        self.assert_refused_without_side_effects()

    # #1502 WP-E R1: dispatch_review admits the Reviewer model through the
    # shared registry check before the claim; no fallback model is tried.
    CODEX_PREFLIGHT = (TASK, SimpleNamespace(root='/repo/worktree', common_dir='/repo/.git'),
                       HEAD, 'd' * 40, 'codex-reviewer')

    # Owner #2302 P2: an unlisted model of the Reviewer's own family is admitted,
    # so the refused models are of another family or malformed.
    def test_registry_refuses_other_family_and_cross_family_claude_reviewer_model(self):
        for model in ('gemini-unlisted-model', CODEX_REVIEW_MODEL,
                      'anthropic/' + CLAUDE_REVIEW_MODEL):
            with self.subTest(model=model):
                with self.assertRaises(LLMToolError) as raised:
                    self.invoke(reviewer_role={
                        'config_dir': '/private/test-reviewer-account', 'source': 'roles',
                        'model': model})
                self.assertEqual(raised.exception.review_dispatch_code,
                                 'ROLE_MODEL_NOT_ALLOWED')
                self.assert_refused_without_side_effects()

    def test_registry_refuses_other_family_and_cross_family_codex_reviewer_model(self):
        calls = []
        for model in ('gemini-unlisted-model', CLAUDE_REVIEW_MODEL,
                      'openai/' + CODEX_REVIEW_MODEL):
            with self.subTest(model=model):
                with self.assertRaises(LLMToolError) as raised:
                    self.invoke(
                        preflight=[self.CODEX_PREFLIGHT, self.CODEX_PREFLIGHT],
                        codex_runner=lambda **kw: calls.append(kw),
                        reviewer_role={'provider': 'codex', 'config_dir': None,
                                       'source': 'roles', 'model': model})
                self.assertEqual(raised.exception.review_dispatch_code,
                                 'ROLE_MODEL_NOT_ALLOWED')
                self.assert_refused_without_side_effects()
        self.assertEqual(calls, [])

    def test_registry_admits_the_listed_claude_reviewer_model(self):
        result = self.invoke(reviewer_role={
            'config_dir': '/private/test-reviewer-account', 'source': 'roles',
            'model': CLAUDE_REVIEW_MODEL})
        self.assertEqual(result['state'], 'COMPLETED')
        self.assertEqual(len(self.sent), 1)

    def test_resolver_refusal_carries_the_dispatch_code_before_any_claim(self):
        # The real resolver on a temporary home: a cross-family model in the
        # user config is refused after precedence, for either Reviewer.
        root = Path(self.temp.name)
        home = root / 'home'
        config = user_config_path(home)
        config.parent.mkdir(parents=True)
        real = self.real_resolve_role
        for name, model, preflight in (
                ('reviewer', CODEX_REVIEW_MODEL, self.preflight),
                ('codex-reviewer', CLAUDE_REVIEW_MODEL, self.CODEX_PREFLIGHT)):
            with self.subTest(role=name):
                config.write_text(yaml.safe_dump({'roles': {name: {'model': model}}}),
                                  encoding='utf-8')
                with patch.object(review_dispatch, '_preflight',
                                  side_effect=[preflight, preflight]), \
                        patch.object(review_dispatch.worker_dispatch, 'evaluate',
                                     return_value=SimpleNamespace(allowed=True,
                                                                  reason_code='')), \
                        patch.object(review_dispatch.role_config, 'resolve_role',
                                     side_effect=lambda role: real(role, environ={},
                                                                   home=home)):
                    with self.assertRaises(LLMToolError) as raised:
                        review_dispatch.dispatch_review(
                            store=self.store, task_id=TASK, executor_task='executor-d6',
                            pr_number=42, version=1, github_get=_no_rule_files_github_get(),
                            create_d6=lambda **kw: self.created.append(kw),
                            dispatch_session=lambda **kw: (
                                self.sent.append(kw) or 'native-session'),
                            bind_session=lambda **kw: self.bound.append(kw),
                            prompt_renderer=lambda *_: 'bound prompt',
                            codex_runner=lambda **kw: self.sent.append(kw))
                self.assertEqual(raised.exception.role_config_code, 'ROLE_MODEL_NOT_ALLOWED')
                self.assertEqual(raised.exception.review_dispatch_code,
                                 'ROLE_MODEL_NOT_ALLOWED')
                self.assert_refused_without_side_effects()

    def test_launch_helpers_refuse_other_family_and_cross_family_models(self):
        task = {'task_id': TASK, 'run_id': 'c' * 32,
                'task_binding': {'contract_digest': 'd' * 64}}
        for model in ('gemini-unlisted-model', CLAUDE_REVIEW_MODEL,
                      'OPENAI/' + CODEX_REVIEW_MODEL):
            with self.subTest(launch='codex', model=model), \
                    patch.object(review_dispatch.shutil, 'which') as which, \
                    patch.object(review_dispatch.subprocess, 'run') as run:
                for call in (
                        lambda: review_dispatch._codex_argv('/bin/codex', '/repo/r',
                                                            model=model),
                        lambda: review_dispatch._dispatch_codex(
                            reviewer_root='/repo/r', prompt='p', task=task, head=HEAD,
                            model=model)):
                    with self.assertRaises(LLMToolError) as raised:
                        call()
                    self.assertEqual(raised.exception.review_dispatch_code,
                                     'ROLE_MODEL_NOT_ALLOWED')
                which.assert_not_called()
                run.assert_not_called()
        for model in ('gemini-unlisted-model', CODEX_REVIEW_MODEL,
                      'anthropic/' + CLAUDE_REVIEW_MODEL, None):
            with self.subTest(launch='claude', model=model), \
                    patch.object(review_dispatch.subprocess, 'run') as run:
                with self.assertRaises(LLMToolError) as raised:
                    review_dispatch._dispatch(task_id='reviewer-task', prompt='p',
                                              repo_root='/repo', env={}, model=model)
                self.assertEqual(raised.exception.review_dispatch_code,
                                 'ROLE_MODEL_NOT_ALLOWED')
                run.assert_not_called()

    def test_claude_bridge_receives_the_admitted_model_explicitly(self):
        receipt = SimpleNamespace(returncode=0, stdout=json.dumps({
            'result': 'DELIVERED', 'actual_session_id': 'native-session'}).encode('utf-8'))
        # The listed model and (Owner #2302 P2) another Claude-family model.
        for model in (CLAUDE_REVIEW_MODEL, 'claude-fable-5-2'):
            with self.subTest(model=model), \
                    patch.object(review_dispatch.subprocess, 'run', return_value=receipt) as run:
                session = review_dispatch._dispatch(task_id='reviewer-task', prompt='p',
                                                    repo_root='/repo', env={}, model=model)
                self.assertEqual(session, 'native-session')
                argv = run.call_args.args[0]
                self.assertEqual(argv[argv.index('--model') + 1], model)
                self.assertEqual(argv[argv.index('--name') + 1], 'claude-reviewer')

    def test_replay_after_restart_returns_claim_without_redispatch(self):
        first = self.invoke()
        restarted = DurableFakeStore(self.store.path)
        second = self.invoke_store(restarted)
        self.assertEqual(second['verdict_post']['state'], 'IN_PROGRESS')
        self.assertEqual(second, dict(first, verdict_post=second['verdict_post']))
        self.assertEqual(len(self.sent), 1)

    def test_new_head_and_version_get_a_separate_one_shot_claim(self):
        def dispatch(head, version):
            executor = self.executor
            preflight = (TASK, executor, head, 'd' * 40, 'claude-reviewer')
            with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                    patch.object(review_dispatch.worker_dispatch, 'evaluate',
                                 return_value=SimpleNamespace(allowed=True, reason_code='')), \
                    patch.object(review_dispatch, '_resolve_github_login',
                                 return_value='reviewer-user'):
                return review_dispatch.dispatch_review(
                    store=self.store, task_id=TASK, executor_task='executor-d6',
                    pr_number=42, version=version,
                    github_get=_no_rule_files_github_get(head=head),
                    create_d6=lambda **_: None,
                    claude_runner=lambda **kw: formal_answer(session=f'native-{version}', **kw),
                    bind_session=lambda **_: None,
                    prompt_renderer=lambda *_: 'prompt')

        first = dispatch(HEAD, 1)
        replay = dispatch(HEAD, 1)
        later = dispatch('e' * 40, 2)
        self.assertEqual(replay, dict(first, verdict_post={'state': 'IN_PROGRESS'}))
        self.assertEqual(later['state'], 'COMPLETED')
        self.assertEqual(len(self.store.get(TASK)['review_dispatch_claim']), 2)
        self.assertEqual(len(self.sent), 0)

    def test_used_version_on_another_head_is_refused_and_names_next_free_version(self):
        def dispatch(head, version, pr_number=42, executor_task='executor-d6'):
            executor = self.executor
            preflight = (TASK, executor, head, 'd' * 40, 'claude-reviewer')
            with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                    patch.object(review_dispatch.worker_dispatch, 'evaluate',
                                 return_value=SimpleNamespace(allowed=True, reason_code='')), \
                    patch.object(review_dispatch, '_resolve_github_login',
                                 return_value='reviewer-user'):
                return review_dispatch.dispatch_review(
                    store=self.store, task_id=TASK, executor_task=executor_task,
                    pr_number=pr_number, version=version,
                    github_get=_no_rule_files_github_get(pr_number=pr_number, head=head),
                    create_d6=lambda **kw: self.created.append(kw),
                    claude_runner=lambda **kw: self.sent.append(kw) or formal_answer(
                        session=f'native-{version}', **kw),
                    bind_session=lambda **kw: self.bound.append(kw),
                    prompt_renderer=lambda *_: 'prompt')

        first = dispatch(HEAD, 1)
        second = dispatch('c' * 40, 2)
        third = dispatch('d' * 40, 3)
        self.assertEqual(len(self.created), 3)
        self.assertEqual(len(self.sent), 3)
        created_count = len(self.created)
        sent_count = len(self.sent)
        claims_before = list(self.store.get(TASK)['review_dispatch_claim'])

        with self.assertRaises(LLMToolError) as raised:
            dispatch('e' * 40, 2)
        self.assertEqual(raised.exception.review_dispatch_code,
                         'REVIEW_DISPATCH_VERSION_USED')
        self.assertEqual(
            str(raised.exception),
            'Review version 2 is already used for PR 42 on another head; use version 4.')
        self.assertEqual(len(self.created), created_count)
        self.assertEqual(len(self.sent), sent_count)
        self.assertEqual(self.store.get(TASK)['review_dispatch_claim'], claims_before)

        replayed = dispatch('c' * 40, 2)
        self.assertEqual(replayed, dict(second, verdict_post={'state': 'IN_PROGRESS'}))
        self.assertEqual(len(self.created), created_count)
        self.assertEqual(len(self.sent), sent_count)

        # Other PR and executor claims never block a new head dispatch.
        dispatch('c' * 40, 4, pr_number=99)
        dispatch('c' * 40, 4, executor_task='executor-other')
        fourth = dispatch('e' * 40, 4)
        self.assertEqual(fourth['state'], 'COMPLETED')
        self.assertEqual(fourth['version'], 4)
        self.assertEqual(fourth['head_sha'], 'e' * 40)

        # A new version on the same head also creates a new claim.
        fifth = dispatch(HEAD, 5)
        self.assertEqual(fifth['state'], 'COMPLETED')
        self.assertEqual(fifth['version'], 5)
        self.assertEqual(fifth['head_sha'], HEAD)

    def test_github_login_resolution_uses_authenticated_account_and_validates_output(self):
        ai_login = review_dispatch.github_identity.ai_login()
        result = SimpleNamespace(returncode=0, stdout=f'{ai_login}\n'.encode())
        with patch.object(review_dispatch.shutil, 'which', return_value='/bin/gh') as which, \
                patch.object(review_dispatch.subprocess, 'run', return_value=result) as run:
            self.assertEqual(review_dispatch._resolve_github_login(), ai_login)
        which.assert_called_once_with('gh', path=review_dispatch.task_completion._GH_PATH)
        self.assertEqual(run.call_args.args[0], [
            '/bin/gh', 'api', 'user', '--jq', '.login'])
        for invalid in (SimpleNamespace(returncode=1, stdout=b''),
                        SimpleNamespace(returncode=0, stdout=b'not a login')):
            with patch.object(review_dispatch.shutil, 'which', return_value='/bin/gh'), \
                    patch.object(review_dispatch.subprocess, 'run', return_value=invalid), \
                    self.assertRaises(LLMToolError) as raised:
                review_dispatch._resolve_github_login()
            self.assertEqual(raised.exception.review_dispatch_code,
                             'REVIEWER_GITHUB_LOGIN_UNAVAILABLE')

    def test_github_login_unavailable_prevents_reviewer_d6_creation(self):
        error = LLMToolError('Reviewer dispatch refused; details omitted')
        error.review_dispatch_code = 'REVIEWER_GITHUB_LOGIN_UNAVAILABLE'
        with patch.object(review_dispatch, '_preflight',
                          side_effect=[self.preflight, self.preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             return_value={'config_dir': '/private/test-reviewer-account',
                                           'source': 'roles'}), \
                patch.object(review_dispatch, '_resolve_github_login', side_effect=error):
            with self.assertRaises(LLMToolError):
                review_dispatch.dispatch_review(
                    store=self.store, task_id=TASK, executor_task='executor-d6',
                    pr_number=42, github_get=_no_rule_files_github_get(),
                    create_d6=lambda **kw: self.created.append(kw),
                    dispatch_session=lambda **kw: self.sent.append(kw),
                    prompt_renderer=lambda *_: 'bound prompt')
        self.assertEqual(self.created, [])
        self.assertEqual(self.sent, [])

    def invoke_store(self, store):
        original = self.store
        self.store = store
        try:
            return self.invoke()
        finally:
            self.store = original

    def test_crash_after_claim_becomes_unknown_and_is_not_retried(self):
        with self.assertRaises(LLMToolError):
            self.invoke(create=lambda **_: (_ for _ in ()).throw(RuntimeError('crash')))
        self.assertEqual(self.store.get(TASK)['review_dispatch_claim'][0]['state'], 'UNKNOWN')
        before = len(self.sent)
        result = self.invoke_store(DurableFakeStore(self.store.path))
        self.assertEqual(result['state'], 'UNKNOWN')
        self.assertEqual(len(self.sent), before)

    def _preflight_with_recorded_head(self, recorded_head, admitted):
        """Run _preflight with the D6 at HEAD and evidence recording recorded_head."""
        task = {'task_id': TASK, 'run_id': 'c' * 32,
                'task_binding': {'task_id': TASK, 'run_id': 'c' * 32,
                                 'contract_digest': 'd' * 64},
                'developer': {'provider_profile': 'claude'},
                'completion': {'executor_task_id': 'executor-d6', 'evidence': {
                    'common_dir': '/repo/.git',
                    'result': {'result_head': recorded_head}}}}
        executor = SimpleNamespace(root='/repo/worktree', common_dir='/repo/.git',
                                   branch='task-branch', result_sha=HEAD)
        snapshot = SimpleNamespace(root='/repo/worktree', common_dir='/repo/.git',
                                   branch='task-branch', head=HEAD, clean=True)
        completion = review_dispatch.task_completion
        with patch.object(review_dispatch, '_select_reviewer',
                          return_value='codex-reviewer'), \
                patch.object(completion, 'validate_task_binding'), \
                patch.object(completion, 'read_d6_registration', return_value=executor), \
                patch.object(completion, 'collect_git_snapshot', return_value=snapshot), \
                patch.object(completion, '_github_get', return_value={
                    'number': 42, 'head': {'sha': HEAD},
                    'base': {'sha': 'd' * 40}}) as github, \
                patch.object(task_submission_cli, 'result_head_admitted',
                             return_value=admitted) as check:
            try:
                return review_dispatch._preflight(
                    self.store, TASK, 'executor-d6', 42, 2, task=task), check, github
            except LLMToolError as exc:
                return exc, check, github

    def test_preflight_binds_a_newer_head_the_shared_check_admits(self):
        result, check, _ = self._preflight_with_recorded_head('e' * 40, True)
        self.assertEqual(result[2], HEAD)
        check.assert_called_once()
        self.assertEqual(check.call_args.kwargs['recorded_head'], 'e' * 40)
        self.assertEqual(check.call_args.kwargs['head'], HEAD)
        self.assertEqual(check.call_args.kwargs['executor_task'], 'executor-d6')
        self.assertEqual(check.call_args.kwargs['root'], '/repo/worktree')

    def test_preflight_refuses_a_head_the_shared_check_refuses_before_the_pr_read(self):
        result, check, github = self._preflight_with_recorded_head('e' * 40, False)
        self.assertEqual(result.review_dispatch_code,
                         'REVIEW_PROMPT_EXECUTOR_HEAD_MISMATCH')
        check.assert_called_once()
        github.assert_not_called()

    def test_refused_head_creates_no_reviewer_d6_or_claim(self):
        self.store.data.update({
            'task_id': TASK, 'run_id': 'c' * 32,
            'task_binding': {'task_id': TASK, 'run_id': 'c' * 32,
                             'contract_digest': 'd' * 64}})
        refused = LLMToolError('head refused')
        refused.review_dispatch_code = 'REVIEW_PROMPT_EXECUTOR_HEAD_MISMATCH'
        with patch.object(review_dispatch, '_preflight', side_effect=refused):
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch.dispatch_review(
                    store=self.store, task_id=TASK, executor_task='executor-d6',
                    pr_number=42, version=2,
                    create_d6=lambda **_kw: self.fail('Reviewer D6 created'))
        self.assertEqual(raised.exception.review_dispatch_code,
                         'REVIEW_PROMPT_EXECUTOR_HEAD_MISMATCH')
        self.assertNotIn('review_dispatch_claim', self.store.get(TASK))

    def test_head_moved_before_session_dispatch_is_refused(self):
        moved = (TASK, self.executor, 'e' * 40, 'd' * 40, 'claude-reviewer')
        with self.assertRaises(LLMToolError):
            self.invoke(preflight=[self.preflight, moved])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.store.get(TASK)['review_dispatch_claim'][0]['state'], 'UNKNOWN')

    def test_claude_authored_task_dispatches_codex_in_reviewer_d6(self):
        self.store.data.update({
            'developer': {'provider_profile': 'claude'},
            'run_id': 'c' * 32,
            'task_binding': {'contract_digest': 'd' * 64},
        })
        reviewer = SimpleNamespace(root='/repo/reviewer-d6')
        create_args, runner_args = [], []
        # The resolver's own answer for an account that sets no role: this home
        # does not exist, so neither config.yaml nor the environment is read.
        unset_role = self.real_resolve_role(
            'codex-reviewer', environ={}, home=Path(self.temp.name) / 'no-home')
        def create(**kwargs):
            create_args.append(kwargs)
        def run_codex(**kwargs):
            runner_args.append(kwargs)
            return {'thread_id': '0123456789abcdef',
                    'review_text': _codex_review_text(), 'verdict': 'PASS'}
        with patch.object(review_dispatch.task_completion, 'read_d6_registration',
                          return_value=reviewer):
            result = self.invoke(
                preflight=[(TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer'),
                           (TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer')],
                create=create, codex_runner=run_codex, reviewer_role=unset_role)
        self.assertEqual(result['state'], 'COMPLETED')
        self.assertEqual(create_args[0]['reviewer_key'], 'codex-reviewer')
        self.assertEqual(result['account_mode'], 'CODEX_CLI')
        self.assertEqual(runner_args[0]['reviewer_root'], '/repo/reviewer-d6')
        self.assertEqual(runner_args[0]['head'], HEAD)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.bound[0]['session_id'], '0123456789abcdef')
        self.assertEqual(result['review_text'], _codex_review_text())
        self.assertEqual(result['verdict'], 'PASS')
        self.assertEqual(runner_args[0]['model'], CODEX_REVIEW_MODEL)
        self.assertEqual(runner_args[0]['effort'], 'high')
        self.assertEqual(self.store.get(TASK)['review_dispatch_claim'][0]['review_result']['verdict'],
                         'PASS')

    def test_codex_reviewer_role_passes_model_effort_and_records_account_name(self):
        self.store.data.update({
            'developer': {'provider_profile': 'claude'},
            'run_id': 'c' * 32,
            'task_binding': {'contract_digest': 'd' * 64},
        })
        reviewer = SimpleNamespace(root='/repo/reviewer-d6')
        calls = []
        with patch.object(review_dispatch.task_completion, 'read_d6_registration',
                          return_value=reviewer):
            result = self.invoke(
                preflight=[(TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer'),
                           (TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer')],
                codex_runner=lambda **kw: (calls.append(kw) or {
                    'thread_id': '0123456789abcdef',
                    'review_text': _codex_review_text(), 'verdict': 'PASS'}),
                reviewer_role={'provider': 'codex', 'config_dir': '/private/codex-review',
                    'account': 'review-account', 'model': CODEX_REVIEW_MODEL,
                    'effort': 'medium', 'source': 'roles'})
        claim = self.store.get(TASK)['review_dispatch_claim'][0]
        self.assertEqual(result['account_mode'], 'ROLES')
        self.assertEqual(claim['account'], 'review-account')
        self.assertNotIn('/private/codex-review', repr(claim))
        self.assertEqual(calls[0]['model'], CODEX_REVIEW_MODEL)
        self.assertEqual(calls[0]['effort'], 'medium')
        self.assertEqual(calls[0]['config_dir'], '/private/codex-review')

    def test_codex_argv_is_read_only_and_uses_required_profile_and_d6(self):
        review_text = _codex_review_text(run_id='c' * 32, contract='d' * 64)
        verdict = {'task_id': TASK, 'run_id': 'c' * 32,
                   'contract_digest': 'd' * 64, 'head': HEAD, 'verdict': 'PASS',
                   'review': review_text}
        final_review = json.dumps(verdict)
        events = [
            {'type': 'thread.started', 'thread_id': '0123456789abcdef'},
            {'type': 'item.completed', 'item': {
                'type': 'agent_message', 'text': 'intermediate message'}},
            {'type': 'item.completed', 'item': {
                'type': 'agent_message', 'text': final_review}},
        ]
        result = SimpleNamespace(returncode=0, stdout='\n'.join(
            json.dumps(event) for event in events).encode('utf-8'))
        with patch.object(review_dispatch.shutil, 'which', return_value='/bin/codex'), \
                patch.object(review_dispatch.subprocess, 'run', return_value=result) as run:
            review_result = review_dispatch._dispatch_codex(
                reviewer_root='/repo/reviewer-d6', prompt='review prompt',
                task={'task_id': TASK, 'run_id': 'c' * 32,
                      'task_binding': {'contract_digest': 'd' * 64}}, head=HEAD)
        argv = run.call_args.args[0]
        self.assertIn('-s', argv)
        self.assertEqual(argv[argv.index('-s') + 1], 'read-only')
        self.assertEqual(argv[argv.index('--model') + 1], CODEX_REVIEW_MODEL)
        self.assertIn('model_reasoning_effort=high', argv)
        self.assertEqual(argv[argv.index('--cd') + 1], '/repo/reviewer-d6')
        self.assertEqual(run.call_args.kwargs['cwd'], '/repo/reviewer-d6')
        # #2281 (Owner 2026-11-19): the Codex Reviewer run uses the 3 h role default.
        self.assertEqual(run.call_args.kwargs['timeout'],
                         review_dispatch.developer_routes.role_timeout('codex-reviewer'))
        self.assertEqual(run.call_args.kwargs['timeout'], 10800)
        self.assertEqual(review_result, {'thread_id': '0123456789abcdef',
                                         'review_text': review_text,
                                         'verdict': 'PASS'})
        self.assertEqual(run.call_args.kwargs['env']['PATH'], '/bin:/usr/bin:/bin')
        for flag in ('--no-daemon', '--ignore-user-config', '--ignore-rules',
                     '--ephemeral', '--strict-config'):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index('--ask-for-approval') + 1], 'never')
        self.assertEqual(argv[1:5], [
            '--no-daemon', '--ask-for-approval', 'never', 'exec'])
        developer_argv = task_submission_cli.codex_direct_developer._argv(
            '/bin/codex', '/repo/reviewer-d6', 'gpt-6-luna', 'high',
            pycache_prefix='/tmp/codex-reviewer-pycache',
            command_path='/bin:/usr/bin')
        self.assertEqual(argv[1:5], developer_argv[1:5])

    def test_nonzero_codex_exit_message_holds_no_stderr_text(self):
        # #1946: the refusal names no stderr text, screened or not.
        fake_stderr = b'codex reviewer failed safely'
        result = SimpleNamespace(returncode=2, stdout=b'', stderr=fake_stderr)
        with patch.object(review_dispatch.shutil, 'which', return_value='/bin/codex'), \
                patch.object(review_dispatch.subprocess, 'run', return_value=result), \
                patch.object(task_submission_cli, '_screen_text',
                             wraps=task_submission_cli._screen_text) as screen:
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch._dispatch_codex(
                    reviewer_root='/repo/reviewer-d6', prompt='review prompt',
                    task={'task_id': TASK}, head=HEAD)
        screen.assert_not_called()
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertEqual(str(raised.exception),
                         'Codex Reviewer exited unsuccessfully; details omitted')
        self.assertNotIn('failed safely', str(raised.exception))

    def test_codex_review_parser_requires_standard_bound_review_text(self):
        raw = _codex_event_stream(_codex_review_text(version=2))
        parsed = review_dispatch._parse_codex_review(
            raw, task_id=TASK, run_id='c' * 32, contract_digest='d' * 64,
            head=HEAD, version=2)
        self.assertEqual(parsed['review_text'], _codex_review_text(version=2))
        self.assertEqual(parsed['verdict'], 'PASS')
        classified = review_result._comment_verdict(
            {'body': parsed['review_text'], 'id': 1,
             'created_at': '2026-10-27T01:00:00Z'},
            head=HEAD, version=2,
            task={'task_id': TASK, 'run_id': 'c' * 32,
                  'task_binding': {'contract_digest': 'd' * 64},
                  'developer': {'provider_profile': 'claude'}})
        self.assertEqual(classified[2], 'REVIEW_PASS')
        malformed = _codex_event_stream(_codex_review_text().replace(
            'actor=Codex', 'actor=Claude'))
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_codex_review(
                malformed, task_id=TASK, run_id='c' * 32,
                contract_digest='d' * 64, head=HEAD)
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')

        for review_text in (_codex_review_text().replace(
                'actor=Codex ', ' actor=Codex ', 1),
                _codex_review_text().replace(
                    'Verdict: PASS', ' Verdict: PASS', 1)):
            with self.subTest(review_text=review_text):
                with self.assertRaises(LLMToolError) as raised:
                    review_dispatch._parse_codex_review(
                        _codex_event_stream(review_text), task_id=TASK,
                        run_id='c' * 32, contract_digest='d' * 64, head=HEAD)
                self.assertEqual(raised.exception.review_dispatch_code,
                                 'REVIEW_NOT_POSTED')

    def test_refused_codex_review_includes_only_a_screened_bounded_excerpt(self):
        final_bytes = 'not a review object: ' + ('界' * 3000)
        raw_bytes = ('\n'.join((
            json.dumps({'type': 'thread.started', 'thread_id': '0123456789abcdef'}),
            json.dumps({'type': 'item.completed', 'item': {
                'type': 'agent_message', 'text': final_bytes}}))).encode('utf-8'))
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_codex_review(
                raw_bytes, task_id=TASK, run_id='c' * 32,
                contract_digest='d' * 64, head=HEAD)
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertEqual(raised.exception.review_failure_reason, 'VERDICT_NOT_JSON')
        excerpt = raised.exception.review_excerpt
        self.assertLessEqual(len(excerpt.encode('utf-8')), 2048)
        self.assertLessEqual(len(excerpt.splitlines()), 40)
        self.assertTrue(final_bytes.startswith(excerpt))
        self.assertEqual(str(raised.exception), 'Reviewer dispatch refused: VERDICT_NOT_JSON; '
                         + review_dispatch._reply_shape(excerpt))
        self.assertNotIn('not a review object', str(raised.exception))

        final_lines = '\n'.join(f'line {i:02d} content' for i in range(60))
        raw_lines = ('\n'.join((
            json.dumps({'type': 'thread.started', 'thread_id': '0123456789abcdef'}),
            json.dumps({'type': 'item.completed', 'item': {
                'type': 'agent_message', 'text': final_lines}}))).encode('utf-8'))
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_codex_review(
                raw_lines, task_id=TASK, run_id='c' * 32,
                contract_digest='d' * 64, head=HEAD)
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertEqual(raised.exception.review_failure_reason, 'VERDICT_NOT_JSON')
        excerpt_lines = raised.exception.review_excerpt
        self.assertEqual(len(excerpt_lines.splitlines()), 40)
        self.assertLessEqual(len(excerpt_lines.encode('utf-8')), 2048)
        self.assertTrue(final_lines.startswith(excerpt_lines))
        self.assertEqual(excerpt_lines, '\n'.join(f'line {i:02d} content' for i in range(40)))
        self.assertEqual(str(raised.exception), 'Reviewer dispatch refused: VERDICT_NOT_JSON; '
                         + review_dispatch._reply_shape(excerpt_lines))
        self.assertNotIn('content', str(raised.exception))

        hidden = _runtime_parts(
            'not a review object: ', 'api', '_key', ' = ', 'abcdefghijkl', 'mnop')
        raw_hidden = ('\n'.join((
            json.dumps({'type': 'thread.started', 'thread_id': '0123456789abcdef'}),
            json.dumps({'type': 'item.completed', 'item': {
                'type': 'agent_message', 'text': hidden}}))).encode('utf-8'))
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_codex_review(
                raw_hidden, task_id=TASK, run_id='c' * 32,
                contract_digest='d' * 64, head=HEAD)
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertEqual(raised.exception.review_failure_reason, 'VERDICT_NOT_JSON')
        self.assertEqual(raised.exception.review_excerpt,
                         review_dispatch.REVIEW_OUTPUT_WITHHELD)
        self.assertEqual(str(raised.exception),
                         'Reviewer dispatch refused; details omitted')

        clean_prefix = ('safe review line without sensitive data\n' * 60)
        hidden_past = clean_prefix + _runtime_parts(
            'api', '_key', ' = ', 'abcdefghijkl', 'mnop')
        raw_hidden_past = ('\n'.join((
            json.dumps({'type': 'thread.started', 'thread_id': '0123456789abcdef'}),
            json.dumps({'type': 'item.completed', 'item': {
                'type': 'agent_message', 'text': hidden_past}}))).encode('utf-8'))
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_codex_review(
                raw_hidden_past, task_id=TASK, run_id='c' * 32,
                contract_digest='d' * 64, head=HEAD)
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertEqual(raised.exception.review_failure_reason, 'VERDICT_NOT_JSON')
        self.assertEqual(raised.exception.review_excerpt,
                         review_dispatch.REVIEW_OUTPUT_WITHHELD)
        self.assertEqual(str(raised.exception),
                         'Reviewer dispatch refused; details omitted')

        control_text = 'not a review object: \x00 control char'
        raw_control = ('\n'.join((
            json.dumps({'type': 'thread.started', 'thread_id': '0123456789abcdef'}),
            json.dumps({'type': 'item.completed', 'item': {
                'type': 'agent_message', 'text': control_text}}))).encode('utf-8'))
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_codex_review(
                raw_control, task_id=TASK, run_id='c' * 32,
                contract_digest='d' * 64, head=HEAD)
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertEqual(raised.exception.review_failure_reason, 'VERDICT_NOT_JSON')
        self.assertEqual(raised.exception.review_excerpt,
                         review_dispatch.REVIEW_OUTPUT_WITHHELD)
        self.assertEqual(str(raised.exception),
                         'Reviewer dispatch refused; details omitted')

        without_final = json.dumps({
            'type': 'thread.started', 'thread_id': '0123456789abcdef'}).encode('utf-8')
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_codex_review(
                without_final, task_id=TASK, run_id='c' * 32,
                contract_digest='d' * 64, head=HEAD)
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertEqual(raised.exception.review_failure_reason, 'NO_FINAL_MESSAGE')
        self.assertEqual(raised.exception.review_excerpt,
                         review_dispatch.REVIEW_OUTPUT_ABSENT)
        self.assertEqual(str(raised.exception),
                         'Reviewer dispatch refused; details omitted')

    def test_malformed_or_misbinding_codex_verdict_is_refused(self):
        raw = (b'{"type":"item.completed","item":{"type":"agent_message",'
               b'"text":"{\\"task_id\\":\\"wrong\\",\\"run_id\\":\\"run\\",'
               b'\\"contract_digest\\":\\"digest\\",\\"head\\":\\"head\\",'
               b'\\"verdict\\":\\"PASS\\"}"}}')
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_codex_review(
                raw, task_id=TASK, run_id='run', contract_digest='digest', head=HEAD)
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')

    def test_1163_not_jsonl_keeps_only_the_bad_line_shape(self):
        started = json.dumps({'type': 'thread.started', 'thread_id': '0123456789abcdef'})
        cases = (
            ((started + '\nWarning: unexpected banner abc123\n').encode('utf-8'),
             'OUTPUT_SHAPE line=2 of 2 bytes=33 first=letter'),
            (b'{"type": broken\n', 'OUTPUT_SHAPE line=1 of 1 bytes=15 first=brace'),
            (b'  9 lives\n', 'OUTPUT_SHAPE line=1 of 1 bytes=9 first=digit'),
            (b'\xff\xfe', 'OUTPUT_SHAPE utf8=invalid bytes=2'))
        for raw, shape in cases:
            with self.subTest(shape=shape), self.assertRaises(LLMToolError) as raised:
                self._parse(raw)
            exc = raised.exception
            self.assertEqual(exc.review_dispatch_code, 'REVIEW_NOT_POSTED')
            self.assertEqual(exc.review_failure_reason, 'OUTPUT_NOT_JSONL')
            self.assertEqual(exc.review_excerpt, shape)
            self.assertNotIn('banner', exc.review_excerpt)
            self.assertEqual(str(exc), 'Reviewer dispatch refused; details omitted')
        self.assertEqual(review_dispatch._jsonl_shape(started.encode('utf-8')),
                         'OUTPUT_SHAPE no_bad_line lines=1')
        self.assertEqual(review_dispatch._jsonl_shape('text'), 'OUTPUT_SHAPE unavailable')

    def _parse(self, raw):
        return review_dispatch._parse_codex_review(
            raw, task_id=TASK, run_id='c' * 32, contract_digest='d' * 64, head=HEAD)

    def _fake_screen(self):
        # A fake screen: these tests check the refusal flow, not the detector.
        return patch.object(task_submission_cli, '_screen_text',
                            return_value=SCREENED_EXCERPT)

    def _refusal(self, raw):
        """Parse a refused reply with a fake screen; return the error and the fake."""
        with self._fake_screen() as screen, self.assertRaises(LLMToolError) as raised:
            self._parse(raw)
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        return raised.exception, screen

    def assert_screened_excerpt_only(self, exc, screen, raw):
        # The whole reply is screened first, then the cut excerpt is screened,
        # and the message holds only fixed words and the shape (#1938).
        self.assertEqual(screen.call_count, 2)
        final = review_dispatch._codex_final_message(raw)
        (first_text, first_limit), _ = screen.call_args_list[0]
        self.assertEqual(first_text, final)
        self.assertEqual(first_limit, review_dispatch._CODEX_REVIEW_MAX_OUTPUT)
        (second_text, second_limit), _ = screen.call_args_list[1]
        self.assertEqual(second_limit, 2048)
        self.assertTrue(final.startswith(second_text))
        self.assertEqual(exc.review_excerpt, SCREENED_EXCERPT)
        self.assertEqual(str(exc), 'Reviewer dispatch refused: %s; %s' % (
            exc.review_failure_reason, review_dispatch._reply_shape(SCREENED_EXCERPT)))
        self.assertNotIn(SCREENED_EXCERPT, str(exc))

    def test_wrong_or_missing_binding_line_refuses_with_a_right_json_reply(self):
        text = _codex_review_text()
        binding = text.splitlines()[-1]
        cases = {
            'wrong digest': (text.replace('contract=' + 'd' * 64, 'contract=' + 'e' * 64),
                             'e' * 64),
            'truncated digest': (text.replace('contract=' + 'd' * 64,
                                              'contract=' + 'd' * 63), 'd' * 63),
            'missing line': (text.replace('\n' + binding, ''), 'Verdict: PASS'),
        }
        for name, (review_text, returned) in cases.items():
            for changes in ({}, {'contract_digest': 'd' * 64}):
                with self.subTest(case=name, json=changes):
                    raw = _codex_event_stream(review_text, **changes)
                    exc, screen = self._refusal(raw)
                    self.assertEqual(exc.review_failure_reason,
                                     'REVIEW_BINDING_LINE_MISSING')
                    self.assert_screened_excerpt_only(exc, screen, raw)
                    for value in (returned, TASK, 'c' * 32, HEAD):
                        self.assertNotIn(value, str(exc))

    def test_json_contract_digest_value_is_ignored_when_the_binding_line_is_exact(self):
        for value in ('d' * 63, 'd' * 64 + 'x', 'e' * 64, '', None, 7, ['d']):
            with self.subTest(value=value):
                parsed = self._parse(_codex_event_stream(
                    _codex_review_text(), contract_digest=value))
                self.assertEqual(parsed['verdict'], 'PASS')
                self.assertEqual(parsed['review_text'], _codex_review_text())
        parsed = self._parse(_codex_event_stream(_codex_review_text()))
        self.assertEqual(parsed['verdict'], 'PASS')

    def test_wrong_json_binding_key_refuses_and_names_only_that_key(self):
        returned = {'task_id': 'e' * 32, 'run_id': 'f' * 32, 'head': 'e' * 40}
        expected = {'task_id': TASK, 'run_id': 'c' * 32, 'head': HEAD}
        for key, value in returned.items():
            with self.subTest(key=key):
                exc, screen = self._refusal(
                    _codex_event_stream(_codex_review_text(), **{key: value}))
                self.assertEqual(exc.review_failure_reason, 'VERDICT_BINDING_MISMATCH')
                self.assertEqual(exc.review_binding_mismatch_keys, (key,))
                self.assertEqual(str(exc), 'Reviewer dispatch refused: JSON binding keys '
                                           'differ: ' + key)
                self.assertNotIn(value, str(exc))
                self.assertNotIn(expected[key], str(exc))
                # A mismatch adds no reply excerpt, so nothing is screened.
                screen.assert_not_called()
        exc, screen = self._refusal(_codex_event_stream(_codex_review_text(), **returned))
        screen.assert_not_called()
        self.assertEqual(exc.review_failure_reason, 'VERDICT_BINDING_MISMATCH')
        self.assertEqual(exc.review_binding_mismatch_keys, ('task_id', 'run_id', 'head'))
        self.assertEqual(str(exc), 'Reviewer dispatch refused: JSON binding keys differ: '
                                   'task_id, run_id, head')
        for value in (*returned.values(), *expected.values(), 'd' * 64):
            self.assertNotIn(value, str(exc))

    def test_missing_or_extra_json_key_still_refuses_wrong_fields(self):
        for drop, changes in ((('head',), {}), (('task_id',), {'contract_digest': 'd' * 64}),
                              ((), {'note': 'extra'}),
                              ((), {'contract_digest': 'd' * 64, 'note': 'extra'})):
            with self.subTest(drop=drop, changes=changes):
                raw = _codex_event_stream(_codex_review_text(), drop=drop, **changes)
                exc, screen = self._refusal(raw)
                self.assertEqual(exc.review_failure_reason, 'VERDICT_WRONG_FIELDS')
                self.assertIsNone(getattr(exc, 'review_binding_mismatch_keys', None))
                self.assert_screened_excerpt_only(exc, screen, raw)
                for value in ('extra', TASK, 'c' * 32, HEAD, 'd' * 64):
                    self.assertNotIn(value, str(exc))

    def test_binding_mismatch_claim_is_unknown_and_holds_no_returned_value(self):
        self.store.data.update({
            'developer': {'provider_profile': 'claude'},
            'run_id': 'c' * 32,
            'task_binding': {'contract_digest': 'd' * 64},
        })
        wrong_head = 'e' * 40
        raw = _codex_event_stream(_codex_review_text(), head=wrong_head)
        with patch.object(review_dispatch.task_completion, 'read_d6_registration',
                          return_value=SimpleNamespace(root='/repo/reviewer-d6')), \
                self.assertRaises(LLMToolError) as raised:
            self.invoke(
                preflight=[(TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer'),
                           (TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer')],
                codex_runner=lambda **_kw: self._parse(raw))
        self.assertEqual(raised.exception.review_failure_reason, 'VERDICT_BINDING_MISMATCH')
        self.assertNotIn(wrong_head, str(raised.exception))
        claim = self.store.get(TASK)['review_dispatch_claim'][0]
        self.assertEqual(claim['state'], 'UNKNOWN')
        self.assertEqual(claim['failure_reason'], 'VERDICT_BINDING_MISMATCH')
        # The claim names only the differing key, never its value.
        self.assertEqual(claim['binding_mismatch_keys'], ['head'])
        self.assertNotIn(wrong_head, json.dumps(claim))
        self.assertNotIn('review_result', claim)

    def test_other_codex_refusals_store_no_binding_mismatch_keys(self):
        self.store.data.update({
            'developer': {'provider_profile': 'claude'},
            'run_id': 'c' * 32,
            'task_binding': {'contract_digest': 'd' * 64},
        })
        text = _codex_review_text()
        raw = _codex_event_stream(text.replace('contract=' + 'd' * 64,
                                               'contract=' + 'e' * 64))
        with patch.object(review_dispatch.task_completion, 'read_d6_registration',
                          return_value=SimpleNamespace(root='/repo/reviewer-d6')), \
                self._fake_screen() as screen, \
                self.assertRaises(LLMToolError) as raised:
            self.invoke(
                preflight=[(TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer'),
                           (TASK, self.executor, HEAD, 'd' * 40, 'codex-reviewer')],
                codex_runner=lambda **_kw: self._parse(raw))
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertEqual(raised.exception.review_failure_reason,
                         'REVIEW_BINDING_LINE_MISSING')
        self.assert_screened_excerpt_only(raised.exception, screen, raw)
        self.assertNotIn('e' * 64, str(raised.exception))
        claim = self.store.get(TASK)['review_dispatch_claim'][0]
        self.assertEqual(claim['state'], 'UNKNOWN')
        self.assertEqual(claim['failure_reason'], 'REVIEW_BINDING_LINE_MISSING')
        self.assertNotIn('binding_mismatch_keys', claim)
        self.assertNotIn('e' * 64, json.dumps(claim))

    def test_reviewer_selection_is_cross_family_and_unknown_is_refused(self):
        # #1692: the shared all-ALLOWED policy, not the live worker-dispatch.json
        # (its claude-reviewer row is an Owner decision; the real-file cases live
        # in test_worker_dispatch and test_gw_agent_route_wiring).
        worker_policy_fixture.install(self)
        executor = SimpleNamespace(
            result_sha=HEAD, root='/repo/worktree', common_dir='/repo/.git', branch='task')
        snapshot = SimpleNamespace(
            head=HEAD, root='/repo/worktree', common_dir='/repo/.git', branch='task',
            clean=True)
        task = {
            'task_id': TASK, 'run_id': 'c' * 32,
            'task_binding': {'contract_digest': 'd' * 64},
            'developer': {'provider_profile': 'claude'},
            'completion': {'executor_task_id': 'executor-d6',
                           'evidence': {'common_dir': '/repo/.git'}},
        }
        pull = {'number': 42, 'head': {'sha': HEAD}, 'base': {'sha': 'c' * 40}}
        with patch.object(review_dispatch.task_completion, 'validate_task_binding'), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=executor), \
                patch.object(review_dispatch.task_completion, 'collect_git_snapshot',
                             return_value=snapshot), \
                patch.object(review_dispatch.task_completion, '_github_get',
                             return_value=pull):
            self.assertEqual(review_dispatch._preflight(
                self.store, TASK, 'executor-d6', 42, 1, task=task)[4], 'codex-reviewer')
            task['developer']['provider_profile'] = 'codex'
            self.assertEqual(review_dispatch._preflight(
                self.store, TASK, 'executor-d6', 42, 1, task=task)[4], 'claude-reviewer')
            for family in ('opencode', 'company-gw', 'agy'):
                task['developer']['provider_profile'] = family
                if family == 'agy':
                    task['developer']['model'] = 'gemini-2.5-pro'
                # #289: the shipped order (codex-reviewer, claude-reviewer) makes
                # codex-reviewer the default for a non-Claude author too; it is
                # still cross-family, and the absent-key legacy default is
                # covered by test_reviewer_order_289.
                self.assertEqual(review_dispatch._preflight(
                    self.store, TASK, 'executor-d6', 42, 1, task=task)[4],
                    'codex-reviewer')
            task['developer']['provider_profile'] = 'unknown'
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch._preflight(
                    self.store, TASK, 'executor-d6', 42, 1, task=task)
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEWER_FAMILY_UNSUPPORTED')

    def test_missing_developer_family_is_refused_before_d6_for_default_and_explicit(self):
        task = {
            'task_id': TASK, 'run_id': 'c' * 32,
            'task_binding': {'contract_digest': 'd' * 64},
            'completion': {'executor_task_id': 'executor-d6',
                           'evidence': {'common_dir': '/repo/.git'}},
        }
        for developer in (None, {}, {'owner_assignment_ref': 'owner-assignment'}):
            task['developer'] = developer
            for reviewer in (None, 'codex-reviewer'):
                with self.subTest(developer=developer, reviewer=reviewer), \
                        patch.object(review_dispatch.worker_dispatch, 'evaluate') as evaluate, \
                        patch.object(review_dispatch.task_completion,
                                     'read_d6_registration') as read_d6:
                    with self.assertRaises(LLMToolError) as raised:
                        review_dispatch._preflight(
                            self.store, TASK, 'executor-d6', 42, 1,
                            task=task, reviewer=reviewer)
                    self.assertEqual(raised.exception.review_dispatch_code,
                                     'REVIEWER_FAMILY_UNSUPPORTED')
                    evaluate.assert_not_called()
                    read_d6.assert_not_called()

    def test_paused_worker_policy_refuses_before_claim_or_side_effect(self):
        with self.assertRaises(LLMToolError):
            self.invoke(policy=False)
        self.assertNotIn('review_dispatch_claim', self.store.get(TASK))
        self.assertEqual(self.created, [])

    def test_wrong_family_is_never_selected(self):
        with patch.object(review_dispatch, '_preflight', side_effect=LLMToolError('unsupported')):
            with self.assertRaises(LLMToolError):
                review_dispatch.dispatch_review(
                    store=self.store, task_id=TASK, executor_task='executor-d6',
                    pr_number=42, create_d6=lambda **kw: self.created.append(kw))
        self.assertEqual(self.created, [])
        self.assertNotIn('review_dispatch_claim', self.store.get(TASK))

    def test_dirty_executor_refuses_before_claim_or_adapter_calls(self):
        # #1692: the default claude-reviewer must pass the gate so the dirty
        # executor check is reached; use the shared all-ALLOWED policy, not the
        # live worker-dispatch.json, whose rows are Owner decisions (#289).
        worker_policy_fixture.install(self)
        task = {
            'task_id': TASK, 'run_id': 'run',
            'task_binding': {'contract_digest': 'd' * 64},
            'developer': {'provider_profile': 'codex'},
            'completion': {'executor_task_id': 'executor-d6',
                           'evidence': {'common_dir': '/repo/.git'}},
        }
        self.store.data = dict(task, record_sha256='c' * 64)
        before = self.store.get(TASK)
        executor = SimpleNamespace(
            result_sha=HEAD, root='/repo/worktree', common_dir='/repo/.git', branch='task')
        snapshot = SimpleNamespace(
            head=HEAD, root='/repo/worktree', common_dir='/repo/.git', branch='task',
            clean=False)
        adapters = []
        with patch.object(review_dispatch.task_completion, 'validate_task_binding'), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=executor), \
                patch.object(review_dispatch.task_completion, 'collect_git_snapshot',
                             return_value=snapshot):
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch.dispatch_review(
                    store=self.store, task_id=TASK, executor_task='executor-d6',
                    pr_number=42,
                    create_d6=lambda **kwargs: adapters.append(('create', kwargs)),
                    dispatch_session=lambda **kwargs: adapters.append(('dispatch', kwargs)),
                    bind_session=lambda **kwargs: adapters.append(('bind', kwargs)))
        self.assertEqual(raised.exception.review_dispatch_code,
                         'REVIEW_PROMPT_EXECUTOR_DIRTY')
        self.assertEqual(adapters, [])
        self.assertEqual(self.store.get(TASK), before)


    def test_cli_routes_review_dispatch_to_dispatcher(self):
        with patch('llmtool.source_freshness.require_fresh_source', return_value='OK'), \
                patch.object(task_submission_cli, 'run_task_review_dispatch', return_value=17) as dispatch, \
                patch.object(cli, 'run_task_inspect', side_effect=AssertionError('inspector called')):
            self.assertEqual(cli.main(['task', 'review-dispatch', TASK,
                                       '--executor-task', 'executor-d6', '--pr', '42']), 17)
        dispatch.assert_called_once()

    def test_cli_prints_review_dispatch_refusal_code(self):
        codes = ('PAUSED', 'REVIEWER_ROUTE_UNIMPLEMENTED',
                 'REVIEW_PROMPT_PR_HEAD_MISMATCH',
                 'REVIEW_DISPATCH_CLAIM_MISMATCH', 'REVIEW_DISPATCH_OUTCOME_UNKNOWN',
                 'REVIEW_DISPATCH_VERSION_USED')
        for code in codes:
            error = LLMToolError('Reviewer dispatch refused; details omitted')
            error.review_dispatch_code = code
            output = io.StringIO()
            with self.subTest(code=code), \
                    patch('llmtool.source_freshness.require_fresh_source', return_value='OK'), \
                    patch.object(
                    task_submission_cli, 'run_task_review_dispatch', side_effect=error), \
                    redirect_stderr(output):
                self.assertEqual(cli.main(['task', 'review-dispatch', TASK,
                                           '--executor-task', 'executor-d6', '--pr', '42']), 1)
            self.assertIn('llmtool: review-dispatch refused: ' + code, output.getvalue())


def _real_store(tmp_path):
    task_id, run_id = 'a' * 32, 'b' * 32
    contract = {
        'schema_version': 1, 'contract_version': 1, 'task_id': task_id,
        'goal': 'test formal review dispatch claims',
        'authorized_scope': ['pm-planning'],
        'criteria': [{'criterion_id': 'pm_response',
                      'description': 'Record the selected PM response or a truthful unavailable outcome.',
                      'kind': 'ARTIFACT'}],
        'forbidden_scope': [],
        'previous_digest': None,
    }
    parsed = task_store.parse_task_contract(json.dumps(contract))
    record = {
        'schema_version': 2, 'task_id': task_id, 'run_id': run_id,
        'pm_session_id': 'pm-test', 'pm_provider_profile': 'test',
        'pm_provider_type': 'test', 'pm_model': None,
        'pm_route_binding': {'type': 'test', 'model': None, 'base_url': None},
        'backend_session_semantics': 'NOT_STARTED', 'native_session_id': None,
        'state': 'PM_PENDING', 'created_at': '2026-10-27T00:00:00Z',
        'updated_at': '2026-10-27T00:00:00Z', 'task_contract': contract,
        'task_binding': vars(parsed.binding(run_id)),
        'request': 'test formal review dispatch claims',
        'request_sha256': hashlib.sha256(
            b'test formal review dispatch claims').hexdigest(),
        'response': None, 'usage': None,
        'error_code': None, 'developer': None, 'pm_assignment': None,
        'completion': None,
    }
    store = task_store.TaskStore(Path(tmp_path).resolve())
    store.create(record)
    return store, task_id


def _codex_review_text(*, run_id='c' * 32, contract='d' * 64, version=1):
    return ('<!-- activity: type=review_verdict actor=Codex target=PM status=PASS -->\n'
            f'Verdict: PASS | Version: v{version} | HEAD: {HEAD}\n'
            'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n'
            f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={run_id} '
            f'contract={contract} head={HEAD}')


def _codex_event_stream(review_text, *, drop=(), plain=None, **changes):
    """Codex JSONL with the current reply shape; changes add or replace JSON keys."""
    if plain or (plain is None and not changes and not drop and (
            not review_text.strip().startswith(('<!--', '{')))):
        events = [
            {'type': 'thread.started', 'thread_id': '0123456789abcdef'},
            {'type': 'item.completed', 'item': {
                'type': 'agent_message', 'text': review_text}},
        ]
        return '\n'.join(json.dumps(event) for event in events).encode('utf-8')
    verdict = {'task_id': TASK, 'run_id': 'c' * 32, 'head': HEAD,
               'verdict': 'PASS', 'review': review_text}
    verdict.update(changes)
    for key in drop:
        del verdict[key]
    events = [
        {'type': 'thread.started', 'thread_id': '0123456789abcdef'},
        {'type': 'item.completed', 'item': {
            'type': 'agent_message', 'text': json.dumps(verdict)}},
    ]
    return '\n'.join(json.dumps(event) for event in events).encode('utf-8')


def _codex_stream_with_events(*extra_events, review_text=None):
    if review_text is None:
        review_text = _codex_review_text(run_id='c' * 32, contract='d' * 64)
    verdict = {'task_id': TASK, 'run_id': 'c' * 32, 'head': HEAD,
               'verdict': 'PASS', 'review': review_text}
    events = [
        {'type': 'thread.started', 'thread_id': '0123456789abcdef'},
        *extra_events,
        {'type': 'item.completed', 'item': {
            'type': 'agent_message', 'text': json.dumps(verdict)}},
    ]
    return '\n'.join(json.dumps(event) for event in events).encode('utf-8')


def _claim(*, head=HEAD, version=1, reviewer='reviewer-a'):
    stamp = '2026-10-27T00:00:00Z'
    return {'executor_task': 'executor-d6', 'pr': 42, 'head_sha': head,
            'version': version, 'state': 'CLAIMED', 'reviewer_task': reviewer,
            'native_session_id': None, 'account_mode': 'DEFAULT_SECOND_ACCOUNT',
            'claimed_at': stamp, 'updated_at': stamp}


class RealTaskStoreReviewClaimTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        environment = patch.dict(os.environ, {
            'XDG_CONFIG_HOME': str(Path(self.temp.name).resolve() / '.config')})
        environment.start()
        self.addCleanup(environment.stop)
        self.store, self.task_id = _real_store(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def update_claims(self, expected, claims):
        self.store.compare_and_update(
            self.task_id, expected={'record_sha256': expected['record_sha256']},
            review_dispatch_claim=claims)

    def test_claimed_transitions_to_dispatched(self):
        initial = self.store.get(self.task_id)
        claimed = _claim()
        self.update_claims(initial, [claimed])
        current = self.store.get(self.task_id)
        dispatched = dict(claimed, state='DISPATCHED', native_session_id='native-1')
        self.update_claims(current, [dispatched])
        self.assertEqual(self.store.get(self.task_id)['review_dispatch_claim'], [dispatched])

    def test_accepts_role_based_account_modes(self):
        for index, mode in enumerate(('ROLES', 'EXPLICIT', 'LEGACY', 'BUILTIN_DEFAULT')):
            with self.subTest(mode=mode):
                store, task_id = _real_store(Path(self.temp.name) / str(index))
                initial = store.get(task_id)
                claimed = dict(_claim(), account_mode=mode)
                store.compare_and_update(
                    task_id, expected={'record_sha256': initial['record_sha256']},
                    review_dispatch_claim=[claimed])
                self.assertEqual(store.get(task_id)['review_dispatch_claim'], [claimed])

    def test_claimed_transitions_to_completed_with_bound_codex_result(self):
        initial = self.store.get(self.task_id)
        claimed = dict(_claim(), account_mode='CODEX_CLI')
        self.update_claims(initial, [claimed])
        current = self.store.get(self.task_id)
        completed = dict(claimed, state='COMPLETED', native_session_id='codex-thread')
        completed['review_result'] = {
            'task_id': self.task_id, 'run_id': current['run_id'],
            'contract_digest': current['task_binding']['contract_digest'],
            'head': HEAD, 'verdict': 'PASS', 'review_text': _codex_review_text(
                run_id=current['run_id'],
                contract=current['task_binding']['contract_digest']),
        }
        self.update_claims(current, [completed])
        self.assertEqual(self.store.get(self.task_id)['review_dispatch_claim'][0], completed)

    def test_claimed_transitions_to_unknown(self):
        initial = self.store.get(self.task_id)
        claimed = _claim()
        self.update_claims(initial, [claimed])
        current = self.store.get(self.task_id)
        unknown = dict(claimed, state='UNKNOWN', updated_at='2026-10-27T00:01:00Z')
        self.update_claims(current, [unknown])
        self.assertEqual(self.store.get(self.task_id)['review_dispatch_claim'], [unknown])

    def test_rejects_illegal_transition_and_record_corruption(self):
        initial = self.store.get(self.task_id)
        claimed = _claim()
        self.update_claims(initial, [claimed])
        current = self.store.get(self.task_id)
        with self.assertRaises(LLMToolError):
            self.update_claims(current, [dict(claimed, reviewer_task='reviewer-b')])
        with self.assertRaises(LLMToolError) as raised:
            self.update_claims(current, [claimed, dict(_claim(version=2), pr=0)])
        self.assertEqual(getattr(raised.exception, 'task_store_error_code', None),
                         'REVIEW_DISPATCH_CLAIM_INVALID')

    def test_new_head_and_version_get_new_claim_but_same_key_is_one_shot(self):
        claim1 = _claim()
        self.update_claims(self.store.get(self.task_id), [claim1])
        current = self.store.get(self.task_id)
        claim2 = _claim(head='e' * 40, version=2, reviewer='reviewer-b')
        self.update_claims(current, [claim1, claim2])
        saved = self.store.get(self.task_id)
        self.assertEqual(saved['review_dispatch_claim'], [claim1, claim2])
        with self.assertRaises(LLMToolError) as raised:
            self.update_claims(saved, [claim1, claim2, dict(claim1)])
        self.assertEqual(getattr(raised.exception, 'task_store_error_code', None),
                         'REVIEW_DISPATCH_CLAIM_INVALID')

    def test_completed_codex_result_survives_reopen_without_redispatch(self):
        executor = SimpleNamespace(root='/repo/executor', common_dir='/repo/.git')
        preflight = (self.task_id, executor, HEAD, 'e' * 40, 'codex-reviewer')
        reviewer = SimpleNamespace(root='/repo/reviewer')
        # The real parser only accepts text carrying this Task's run-bound line,
        # so the stored verdict carries it too; the replay post checks it.
        task = self.store.get(self.task_id)
        review_text = _codex_review_text(
            run_id=task['run_id'], contract=task['task_binding']['contract_digest']
        ) + '\nFinding: retained finding text'
        calls = []

        def invoke(store, preflights):
            with patch.object(review_dispatch, '_preflight', side_effect=preflights), \
                    patch.object(review_dispatch.worker_dispatch, 'evaluate',
                                 return_value=SimpleNamespace(allowed=True, reason_code='')), \
                    patch.object(review_dispatch, '_resolve_github_login',
                                 return_value='reviewer-user'), \
                    patch.object(review_dispatch.task_completion, 'read_d6_registration',
                                 return_value=reviewer):
                return review_dispatch.dispatch_review(
                    store=store, task_id=self.task_id, executor_task='executor-d6',
                    pr_number=42, github_get=_no_rule_files_github_get(),
                    create_d6=lambda **_: None,
                    bind_session=lambda **_: None, prompt_renderer=lambda *_: 'prompt',
                    codex_runner=lambda **_: (calls.append('called') or {
                        'thread_id': '0123456789abcdef', 'review_text': review_text,
                        'verdict': 'PASS'}))

        first = invoke(self.store, [preflight, preflight])
        reopened = task_store.TaskStore(Path(self.temp.name).resolve())
        second = invoke(reopened, [preflight])
        self.assertEqual(first['state'], 'COMPLETED')
        self.assertEqual(second['review_text'], review_text)
        self.assertEqual(second['verdict'], 'PASS')
        self.assertNotIn('review_result', first)
        self.assertNotIn('review_result', second)
        self.assertEqual(calls, ['called'])
        # The fresh caller owns the post; the replay inside its window waits.
        self.assertEqual(first['verdict_post'], {'state': 'CALLER_POSTING'})
        self.assertEqual(second['verdict_post'], {'state': 'IN_PROGRESS'})

    def test_sensitive_codex_review_text_is_withheld_on_fresh_and_replay(self):
        executor = SimpleNamespace(root='/repo/executor', common_dir='/repo/.git')
        preflight = (self.task_id, executor, HEAD, 'e' * 40, 'codex-reviewer')
        reviewer = SimpleNamespace(root='/repo/reviewer')
        review_text = _codex_review_text() + _runtime_parts(
            '\nFinding: ', 'api', '_key', ' = ', 'abcdefghijkl', 'mnop')
        calls = []

        def invoke(store, preflights):
            with patch.object(review_dispatch, '_preflight', side_effect=preflights), \
                    patch.object(review_dispatch.worker_dispatch, 'evaluate',
                                 return_value=SimpleNamespace(allowed=True, reason_code='')), \
                    patch.object(review_dispatch, '_resolve_github_login',
                                 return_value='reviewer-user'), \
                    patch.object(review_dispatch.task_completion, 'read_d6_registration',
                                 return_value=reviewer):
                return review_dispatch.dispatch_review(
                    store=store, task_id=self.task_id, executor_task='executor-d6',
                    pr_number=42, github_get=_no_rule_files_github_get(),
                    create_d6=lambda **_: None,
                    bind_session=lambda **_: None, prompt_renderer=lambda *_: 'prompt',
                    codex_runner=lambda **_: (calls.append('called') or {
                        'thread_id': '0123456789abcdef', 'review_text': review_text,
                        'verdict': 'PASS'}))

        first = invoke(self.store, [preflight, preflight])
        reopened = task_store.TaskStore(Path(self.temp.name).resolve())
        second = invoke(reopened, [preflight])
        for result in (first, second):
            self.assertEqual(result['verdict'], 'BLOCKED')
            self.assertEqual(result['review_dispatch_code'], 'REVIEW_TEXT_WITHHELD')
            self.assertNotIn('review_text', result)
            self.assertNotIn('review_result', result)
        stored_result = reopened.get(self.task_id)['review_dispatch_claim'][0]['review_result']
        self.assertEqual(stored_result['verdict'], 'BLOCKED')
        self.assertEqual(stored_result['review_text'], '')
        self.assertNotIn(review_text, json.dumps(reopened.get(self.task_id)))
        self.assertNotEqual(stored_result['verdict'], 'PASS')
        self.assertEqual(calls, ['called'])

    def test_binding_mismatch_unknown_claim_is_stored_by_a_real_task_store(self):
        executor = SimpleNamespace(root='/repo/executor', common_dir='/repo/.git')
        preflight = (self.task_id, executor, HEAD, 'e' * 40, 'codex-reviewer')
        reviewer = SimpleNamespace(root='/repo/reviewer')
        task = self.store.get(self.task_id)
        run_id = task['run_id']
        digest = task['task_binding']['contract_digest']
        wrong_head = 'f' * 40
        review_text = _codex_review_text(run_id=run_id, contract=digest)
        raw = _codex_event_stream(review_text, run_id=run_id, head=wrong_head)

        def run_codex(**_kw):
            # The real parser checks the reply against this Task's binding.
            return review_dispatch._parse_codex_review(
                raw, task_id=self.task_id, run_id=run_id,
                contract_digest=digest, head=HEAD)

        with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=reviewer), \
                self.assertRaises(LLMToolError) as raised:
            review_dispatch.dispatch_review(
                store=self.store, task_id=self.task_id, executor_task='executor-d6',
                pr_number=42, github_get=_no_rule_files_github_get(),
                create_d6=lambda **_: None,
                bind_session=lambda **_: None, prompt_renderer=lambda *_: 'prompt',
                codex_runner=run_codex)
        self.assertEqual(raised.exception.review_failure_reason, 'VERDICT_BINDING_MISMATCH')
        self.assertNotIn(wrong_head, str(raised.exception))
        # Reopen from disk: the real store kept the UNKNOWN claim and its key names.
        reopened = task_store.TaskStore(Path(self.temp.name).resolve())
        claims = reopened.get(self.task_id)['review_dispatch_claim']
        self.assertEqual(len(claims), 1)
        claim = claims[0]
        self.assertEqual(claim['state'], 'UNKNOWN')
        self.assertEqual(claim['failure_reason'], 'VERDICT_BINDING_MISMATCH')
        self.assertEqual(claim['binding_mismatch_keys'], ['head'])
        self.assertNotIn('review_result', claim)
        self.assertNotIn(wrong_head, json.dumps(claim))


class VerdictPostTests(unittest.TestCase):
    """#1705: a COMPLETED claim's stored verdict is posted once, verbatim."""

    LOGIN = 'reviewer-user'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store, self.task_id = _real_store(Path(self.temp.name) / 'store')
        self.task = self.store.get(self.task_id)
        self.text = _codex_review_text(
            run_id=self.task['run_id'],
            contract=self.task['task_binding']['contract_digest'])
        self.claim = dict(_claim(), state='COMPLETED', native_session_id='codex-thread',
                          account_mode='CODEX_CLI')
        self.claim['review_result'] = {
            'task_id': self.task_id, 'run_id': self.task['run_id'],
            'contract_digest': self.task['task_binding']['contract_digest'],
            'head': HEAD, 'verdict': 'PASS', 'review_text': self.text}
        self.post_dir = Path(self.temp.name).resolve() / 'posts'
        patcher = patch.object(
            review_dispatch, '_verdict_post_dir',
            lambda _store: review_dispatch._private_post_dir(self.post_dir))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = 1000.0
        self.comments = []
        self.posts = []

    def tearDown(self):
        self.temp.cleanup()

    def comment(self, comment_id, body, login=None):
        return {'id': comment_id, 'user': {'login': login or self.LOGIN}, 'body': body}

    def poster(self, _root, pr_number, body):
        self.posts.append((pr_number, body))
        return self.comment(900 + len(self.posts), body)

    def ensure(self, lister=None, poster=None):
        return review_dispatch._ensure_verdict_posted(
            store=self.store, task=self.task, task_id=self.task_id, claim=self.claim,
            text=self.text, login_resolver=lambda: self.LOGIN, root='/repo/executor',
            lister=lister or (lambda _pr: list(self.comments)),
            poster=poster or self.poster, clock=lambda: self.now,
            allowed=lambda: True)

    def receipt(self):
        name = review_dispatch._verdict_post_name(self.task_id, self.claim)
        return review_dispatch._read_receipt(self.post_dir, name)

    def test_forged_body_by_another_author_is_ignored_and_posted_once(self):
        # Same exact body and binding line, but not written by the posting login.
        self.comments = [self.comment(7, self.text, login='someone-else')]
        first = self.ensure()
        self.assertEqual(first, {'state': 'POSTED', 'comment_id': 901})
        self.assertEqual(self.posts, [(42, self.text)])
        self.assertEqual(self.receipt()['state'], 'POSTED')
        # A replay finds this login's exact comment and never posts again.
        self.comments.append(self.comment(901, self.text))
        second = self.ensure()
        self.assertEqual(second, {'state': 'ALREADY_POSTED', 'comment_id': 901})
        self.assertEqual(len(self.posts), 1)

    def test_comment_without_this_claims_binding_line_does_not_count(self):
        other = self.text.replace('run=' + self.task['run_id'], 'run=' + 'c' * 32)
        self.assertNotEqual(other, self.text)
        self.comments = [self.comment(7, other)]
        self.assertEqual(self.ensure()['state'], 'POSTED')
        self.assertEqual(self.posts, [(42, self.text)])

    def test_fresh_caller_post_is_not_taken_over_until_stale(self):
        verdict_post, keep_text = review_dispatch._reserve_caller_post(
            store=self.store, task_id=self.task_id, claim=self.claim, text=self.text,
            clock=lambda: self.now)
        self.assertEqual((verdict_post, keep_text), ({'state': 'CALLER_POSTING'}, True))
        listed = []

        def lister(pr):
            listed.append(pr)
            return list(self.comments)

        self.now += review_dispatch._VERDICT_POST_STALE_SECONDS - 1
        self.assertEqual(self.ensure(lister=lister), {'state': 'IN_PROGRESS'})
        self.assertEqual((listed, self.posts), ([], []))
        # After the window the caller has ended; a replay takes over and posts.
        self.now += 2
        self.assertEqual(self.ensure(lister=lister)['state'], 'POSTED')
        self.assertEqual(listed, [42])
        self.assertEqual(self.posts, [(42, self.text)])
        self.assertEqual(self.receipt()['owner'], 'dispatch')

    def test_stale_owner_is_fenced_when_a_newer_attempt_claimed(self):
        newer = dict(
            review_dispatch._receipt_identity(self.task_id, self.claim, self.text),
            state='POSTING', owner='dispatch', attempt='f' * 32,
            started_at=self.now, updated_at=self.now)
        name = review_dispatch._verdict_post_name(self.task_id, self.claim)

        def lister_then_newer_attempt(_pr):
            # A newer attempt claims between this owner's list and its post.
            review_dispatch._write_receipt(self.post_dir, name, newer)
            return []

        with self.assertRaises(LLMToolError) as raised:
            self.ensure(lister=lister_then_newer_attempt)
        self.assertEqual(raised.exception.review_verdict_post_code, 'VERDICT_POST_FENCED')
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_VERDICT_POST_FAILED')
        self.assertEqual(self.posts, [])
        # The newer attempt's receipt is left exactly as it wrote it.
        self.assertEqual(self.receipt(), newer)

    def test_stale_owner_is_fenced_when_its_lock_file_was_replaced(self):
        lock = self.post_dir / (
            review_dispatch._verdict_post_name(self.task_id, self.claim) + '.lock')

        def lister_then_new_lock(_pr):
            lock.unlink()
            lock.touch(mode=0o600)
            return []

        with self.assertRaises(LLMToolError) as raised:
            self.ensure(lister=lister_then_new_lock)
        self.assertEqual(raised.exception.review_verdict_post_code, 'VERDICT_POST_FENCED')
        self.assertEqual(self.posts, [])

    def test_already_posted_needs_a_byte_exact_body(self):
        crlf = self.text.replace('\n', '\r\n')
        trailing = self.text + '\n'
        self.assertNotEqual(crlf, self.text)
        # Bound comments by this login whose bytes differ are a conflict, not a match.
        self.comments = [self.comment(7, crlf), self.comment(8, trailing)]
        with self.assertRaises(LLMToolError) as raised:
            self.ensure()
        self.assertEqual(raised.exception.review_verdict_post_code, 'VERDICT_POST_CONFLICT')
        self.assertEqual(self.posts, [])
        self.assertEqual(self.receipt()['state'], 'FAILED')
        # Only the byte-identical comment is reported as already posted.
        self.comments.append(self.comment(9, self.text))
        self.assertEqual(self.ensure(), {'state': 'ALREADY_POSTED', 'comment_id': 9})
        self.assertEqual(self.posts, [])
        self.assertEqual(self.receipt()['comment_id'], 9)

    def test_two_exact_matches_are_a_duplicate_conflict_and_never_posted(self):
        self.comments = [self.comment(7, self.text), self.comment(8, self.text)]
        with self.assertRaises(LLMToolError) as raised:
            self.ensure()
        self.assertEqual(raised.exception.review_verdict_post_code, 'VERDICT_POST_DUPLICATE')
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_VERDICT_POST_FAILED')
        self.assertEqual(self.posts, [])
        receipt = self.receipt()
        self.assertEqual(receipt['state'], 'FAILED')
        self.assertEqual(receipt['code'], 'VERDICT_POST_DUPLICATE')
        # A replay reports the same conflict and still posts nothing.
        with self.assertRaises(LLMToolError) as again:
            self.ensure()
        self.assertEqual(again.exception.review_verdict_post_code, 'VERDICT_POST_DUPLICATE')
        self.assertEqual(self.posts, [])

    def test_duplicate_after_a_posted_receipt_is_not_already_posted(self):
        self.assertEqual(self.ensure(), {'state': 'POSTED', 'comment_id': 901})
        self.comments = [self.comment(901, self.text), self.comment(902, self.text)]
        with self.assertRaises(LLMToolError) as raised:
            self.ensure()
        self.assertEqual(raised.exception.review_verdict_post_code, 'VERDICT_POST_DUPLICATE')
        self.assertEqual(len(self.posts), 1)
        # The POSTED receipt is kept, so the verdict is never posted again.
        self.assertEqual(self.receipt()['state'], 'POSTED')
        self.assertEqual(self.receipt()['comment_id'], 901)

    def test_posted_receipt_durably_records_a_duplicate_conflict(self):
        self.assertEqual(self.ensure(), {'state': 'POSTED', 'comment_id': 901})
        posted = self.receipt()
        self.comments = [self.comment(901, self.text), self.comment(902, self.text)]
        self.now += 5
        with self.assertRaises(LLMToolError) as raised:
            self.ensure()
        self.assertEqual(raised.exception.review_verdict_post_code, 'VERDICT_POST_DUPLICATE')
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_VERDICT_POST_FAILED')
        self.assertFalse(hasattr(raised.exception, 'review_verdict_receipt'))
        self.assertEqual(len(self.posts), 1)
        # The reloaded receipt carries the conflict code and keeps every POSTED fact.
        reloaded = self.receipt()
        self.assertEqual(reloaded['code'], 'VERDICT_POST_DUPLICATE')
        self.assertEqual(reloaded['updated_at'], self.now)
        for key in ('state', 'comment_id', 'verified', 'owner', 'attempt',
                    'started_at', 'text_sha256'):
            self.assertEqual(reloaded[key], posted[key])
        self.assertEqual(reloaded['state'], 'POSTED')
        self.assertEqual(reloaded['comment_id'], 901)
        # A replay reports the same conflict and still never reposts.
        with self.assertRaises(LLMToolError) as again:
            self.ensure()
        self.assertEqual(again.exception.review_verdict_post_code, 'VERDICT_POST_DUPLICATE')
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.receipt()['code'], 'VERDICT_POST_DUPLICATE')

    def test_posted_duplicate_whose_receipt_cannot_be_written_says_so(self):
        self.assertEqual(self.ensure(), {'state': 'POSTED', 'comment_id': 901})
        posted = self.receipt()
        self.comments = [self.comment(901, self.text), self.comment(902, self.text)]

        def refuse_write(*_args, **_kwargs):
            raise review_dispatch._PostError('VERDICT_POST_RECEIPT_WRITE_FAILED')

        with patch.object(review_dispatch, '_write_receipt', refuse_write):
            with self.assertRaises(LLMToolError) as raised:
                self.ensure()
        self.assertEqual(raised.exception.review_verdict_post_code, 'VERDICT_POST_DUPLICATE')
        self.assertEqual(raised.exception.review_verdict_receipt, 'WRITE_FAILED')
        self.assertEqual(len(self.posts), 1)
        # The earlier POSTED receipt is left as it was.
        self.assertEqual(self.receipt(), posted)

    def test_one_exact_match_is_already_posted(self):
        self.comments = [self.comment(7, self.text)]
        self.assertEqual(self.ensure(), {'state': 'ALREADY_POSTED', 'comment_id': 7})
        self.assertEqual(self.posts, [])
        self.assertEqual(self.receipt()['state'], 'POSTED')

    def test_one_exact_match_plus_forged_author_copy_is_already_posted(self):
        self.comments = [self.comment(6, self.text, login='someone-else'),
                         self.comment(7, self.text)]
        self.assertEqual(self.ensure(), {'state': 'ALREADY_POSTED', 'comment_id': 7})
        self.assertEqual(self.posts, [])
        self.assertEqual(self.receipt()['comment_id'], 7)

    def test_created_comment_with_normalized_body_is_reported_unverified(self):
        def normalizing_poster(_root, pr_number, body):
            self.posts.append((pr_number, body))
            return self.comment(77, body.replace('\n', '\r\n'))

        output = self.ensure(poster=normalizing_poster)
        self.assertEqual(output, {'state': 'POSTED_UNVERIFIED', 'comment_id': 77})
        self.assertEqual(self.posts, [(42, self.text)])
        self.assertIs(self.receipt()['verified'], False)


class ReviewRefusalReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        environment = patch.dict(os.environ, {
            'XDG_CONFIG_HOME': str(Path(self.temp.name).resolve() / '.config')})
        environment.start()
        self.addCleanup(environment.stop)
        self.store_dir = Path(self.temp.name).resolve() / 'tasks'
        self.store, self.task_id = _real_store(self.store_dir)
        self.receipt_dir = self.store_dir.parent / 'review-refusals'
        self.executor = SimpleNamespace(root='/repo/executor', common_dir='/repo/.git')
        self.reviewer = SimpleNamespace(root='/repo/reviewer')

    def tearDown(self):
        self.temp.cleanup()

    def _invoke_refusal(self, *, runner=None, version=1, head=HEAD, store=None):
        if store is None:
            store = self.store
        preflight = (self.task_id, self.executor, head, 'd' * 40, 'codex-reviewer')
        with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=self.reviewer):
            return review_dispatch.dispatch_review(
                store=store, task_id=self.task_id, executor_task='executor-d6',
                pr_number=42, version=version,
                github_get=_no_rule_files_github_get(head=head),
                create_d6=lambda **_: None,
                bind_session=lambda **_: None, prompt_renderer=lambda *_: 'prompt',
                codex_runner=runner)

    def test_receipt_modes_and_fields_with_excerpt(self):
        raw = _codex_event_stream('not json output')
        task = self.store.get(self.task_id)
        run_id = task['run_id']
        digest = task['task_binding']['contract_digest']

        def runner(**_kw):
            return review_dispatch._parse_codex_review(
                raw, task_id=self.task_id, run_id=run_id,
                contract_digest=digest, head=HEAD)

        with patch.object(task_submission_cli, '_screen_text',
                          return_value=SCREENED_EXCERPT), \
                self.assertRaises(LLMToolError) as raised:
            self._invoke_refusal(runner=runner)

        exc = raised.exception
        self.assertEqual(exc.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertEqual(exc.review_failure_reason, 'VERDICT_NOT_JSON')
        self.assertTrue(hasattr(exc, 'review_refusal'))
        refusal = exc.review_refusal
        self.assertEqual(refusal['failure_reason'], 'VERDICT_NOT_JSON')
        # #1907: only the fixed-word shape of the screened excerpt is kept.
        self.assertEqual(refusal['excerpt'], review_dispatch._reply_shape(SCREENED_EXCERPT))
        self.assertNotIn('label', refusal)
        self.assertIs(type(refusal['receipt_path']), str)
        receipt_path = Path(refusal['receipt_path'])
        self.assertEqual(receipt_path, self.receipt_dir / f'{self.task_id}-{HEAD}-1.json')

        # Check directory and file permissions
        self.assertEqual(stat.S_IMODE(self.receipt_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(receipt_path.stat().st_mode), 0o600)
        self.assertFalse(self.receipt_dir.is_symlink())

        # Check JSON fields
        content = json.loads(receipt_path.read_text(encoding='utf-8'))
        claim = self.store.get(self.task_id)['review_dispatch_claim'][0]
        self.assertEqual(content['task_id'], self.task_id)
        self.assertEqual(content['pr'], 42)
        self.assertEqual(content['head'], HEAD)
        self.assertEqual(content['version'], 1)
        self.assertEqual(content['reviewer_task'], claim['reviewer_task'])
        self.assertEqual(content['failure_reason'], 'VERDICT_NOT_JSON')
        self.assertEqual(content['not_a_verdict'], True)
        self.assertEqual(content['excerpt'], review_dispatch._reply_shape(SCREENED_EXCERPT))
        self.assertNotIn('label', content)
        self.assertEqual(set(content.keys()), {
            'task_id', 'pr', 'head', 'version', 'reviewer_task',
            'failure_reason', 'recorded_at', 'not_a_verdict', 'excerpt',
            'contract_digest'
        })

    def test_receipt_fields_with_withheld_label(self):
        raw = _codex_event_stream('not json output')
        task = self.store.get(self.task_id)
        run_id = task['run_id']
        digest = task['task_binding']['contract_digest']

        def runner(**_kw):
            return review_dispatch._parse_codex_review(
                raw, task_id=self.task_id, run_id=run_id,
                contract_digest=digest, head=HEAD)

        with patch.object(task_submission_cli, '_screen_text',
                          side_effect=LLMToolError('sensitive')), \
                self.assertRaises(LLMToolError) as raised:
            self._invoke_refusal(runner=runner)

        exc = raised.exception
        refusal = exc.review_refusal
        self.assertEqual(refusal['failure_reason'], 'VERDICT_NOT_JSON')
        self.assertEqual(refusal['label'], 'REVIEW_OUTPUT_WITHHELD')
        self.assertNotIn('excerpt', refusal)
        self.assertIs(type(refusal['receipt_path']), str)
        receipt_path = Path(refusal['receipt_path'])
        content = json.loads(receipt_path.read_text(encoding='utf-8'))
        self.assertEqual(content['label'], 'REVIEW_OUTPUT_WITHHELD')
        self.assertNotIn('excerpt', content)
        self.assertEqual(set(content.keys()), {
            'task_id', 'pr', 'head', 'version', 'reviewer_task',
            'failure_reason', 'recorded_at', 'not_a_verdict', 'label',
            'contract_digest'
        })

    def test_receipt_fields_with_absent_label(self):
        raw = json.dumps({'type': 'thread.started', 'thread_id': '0123456789abcdef'}).encode('utf-8')
        task = self.store.get(self.task_id)
        run_id = task['run_id']
        digest = task['task_binding']['contract_digest']

        def runner(**_kw):
            return review_dispatch._parse_codex_review(
                raw, task_id=self.task_id, run_id=run_id,
                contract_digest=digest, head=HEAD)

        with self.assertRaises(LLMToolError) as raised:
            self._invoke_refusal(runner=runner)

        exc = raised.exception
        refusal = exc.review_refusal
        self.assertEqual(refusal['failure_reason'], 'NO_FINAL_MESSAGE')
        self.assertEqual(refusal['label'], 'REVIEW_OUTPUT_ABSENT')
        self.assertNotIn('excerpt', refusal)
        self.assertIs(type(refusal['receipt_path']), str)
        receipt_path = Path(refusal['receipt_path'])
        content = json.loads(receipt_path.read_text(encoding='utf-8'))
        self.assertEqual(content['label'], 'REVIEW_OUTPUT_ABSENT')
        self.assertNotIn('excerpt', content)
        self.assertEqual(set(content.keys()), {
            'task_id', 'pr', 'head', 'version', 'reviewer_task',
            'failure_reason', 'recorded_at', 'not_a_verdict', 'label',
            'contract_digest'
        })

    def test_prune_at_64_keeps_newest_and_leaves_other_files_untouched(self):
        self.receipt_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        other_txt = self.receipt_dir / 'other.txt'
        other_txt.write_text('preserve me', encoding='utf-8')
        other_json = self.receipt_dir / 'unrelated.json'
        other_json.write_text('{"unrelated": true}', encoding='utf-8')

        import os
        base_time = 1700000000
        for i in range(1, 65):
            path = self.receipt_dir / f'{self.task_id}-{HEAD}-{i}.json'
            path.write_text('{"dummy": true}', encoding='utf-8')
            os.utime(path, (base_time + i, base_time + i))

        raw = _codex_event_stream('not json output')
        task = self.store.get(self.task_id)
        run_id = task['run_id']
        digest = task['task_binding']['contract_digest']

        def runner(**_kw):
            return review_dispatch._parse_codex_review(
                raw, task_id=self.task_id, run_id=run_id,
                contract_digest=digest, head=HEAD, version=65)

        with patch.object(task_submission_cli, '_screen_text',
                          return_value=SCREENED_EXCERPT), \
                self.assertRaises(LLMToolError):
            self._invoke_refusal(runner=runner, version=65)

        # Other files remain untouched
        self.assertTrue(other_txt.exists())
        self.assertEqual(other_txt.read_text(encoding='utf-8'), 'preserve me')
        self.assertTrue(other_json.exists())
        self.assertEqual(other_json.read_text(encoding='utf-8'), '{"unrelated": true}')

        # The oldest matching receipt (#1) was pruned
        self.assertFalse((self.receipt_dir / f'{self.task_id}-{HEAD}-1.json').exists())

        # The newest matching receipt (#65) exists
        self.assertTrue((self.receipt_dir / f'{self.task_id}-{HEAD}-65.json').exists())

        # Exactly 64 matching receipts remain
        matching = [p for p in self.receipt_dir.iterdir()
                    if review_dispatch._RECEIPT_NAME_RE.fullmatch(p.name)]
        self.assertEqual(len(matching), 64)

    def test_symlinked_directory_refused(self):
        target_dir = Path(self.temp.name).resolve() / 'fake-receipts-target'
        target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.receipt_dir.symlink_to(target_dir, target_is_directory=True)

        raw = _codex_event_stream('not json output')
        task = self.store.get(self.task_id)
        run_id = task['run_id']
        digest = task['task_binding']['contract_digest']

        def runner(**_kw):
            return review_dispatch._parse_codex_review(
                raw, task_id=self.task_id, run_id=run_id,
                contract_digest=digest, head=HEAD)

        with patch.object(task_submission_cli, '_screen_text',
                          return_value=SCREENED_EXCERPT), \
                self.assertRaises(LLMToolError) as raised:
            self._invoke_refusal(runner=runner)

        exc = raised.exception
        self.assertEqual(exc.review_failure_reason, 'VERDICT_NOT_JSON')
        self.assertIsNone(exc.review_refusal['receipt_path'])
        self.assertEqual(list(target_dir.iterdir()), [])
        claim = self.store.get(self.task_id)['review_dispatch_claim'][0]
        self.assertEqual(claim['state'], 'UNKNOWN')
        self.assertEqual(claim['failure_reason'], 'VERDICT_NOT_JSON')

    def test_failed_receipt_write_sets_receipt_path_none_and_leaves_claim_intact(self):
        raw = _codex_event_stream('not json output')
        task = self.store.get(self.task_id)
        run_id = task['run_id']
        digest = task['task_binding']['contract_digest']

        def runner(**_kw):
            return review_dispatch._parse_codex_review(
                raw, task_id=self.task_id, run_id=run_id,
                contract_digest=digest, head=HEAD)

        from llmtool import high_debug
        with patch.object(high_debug, '_create_private',
                          side_effect=OSError('disk full')), \
                patch.object(task_submission_cli, '_screen_text',
                             return_value=SCREENED_EXCERPT), \
                self.assertRaises(LLMToolError) as raised:
            self._invoke_refusal(runner=runner)

        exc = raised.exception
        self.assertEqual(exc.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertEqual(exc.review_failure_reason, 'VERDICT_NOT_JSON')
        self.assertIsNone(exc.review_refusal['receipt_path'])
        self.assertEqual(exc.review_refusal['failure_reason'], 'VERDICT_NOT_JSON')
        claim = self.store.get(self.task_id)['review_dispatch_claim'][0]
        self.assertEqual(claim['state'], 'UNKNOWN')
        self.assertEqual(claim['failure_reason'], 'VERDICT_NOT_JSON')

    def test_failed_claim_update_writes_none_and_raises_unchanged(self):
        raw = _codex_event_stream('not json output')
        task = self.store.get(self.task_id)
        run_id = task['run_id']
        digest = task['task_binding']['contract_digest']

        def runner(**_kw):
            return review_dispatch._parse_codex_review(
                raw, task_id=self.task_id, run_id=run_id,
                contract_digest=digest, head=HEAD)

        real_update = self.store.compare_and_update

        def fail_unknown_update(task_id, *, expected, **changes):
            claims = changes.get('review_dispatch_claim', [])
            if any(c.get('state') == 'UNKNOWN' for c in claims):
                raise RuntimeError('claim update failed')
            return real_update(task_id, expected=expected, **changes)

        with patch.object(self.store, 'compare_and_update',
                          side_effect=fail_unknown_update), \
                patch.object(task_submission_cli, '_screen_text',
                             return_value=SCREENED_EXCERPT), \
                self.assertRaises(LLMToolError) as raised:
            self._invoke_refusal(runner=runner)

        exc = raised.exception
        self.assertEqual(exc.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertFalse(hasattr(exc, 'review_refusal'))
        self.assertFalse(self.receipt_dir.exists())

    def test_store_with_no_path_root_writes_none(self):
        class NonPathStore:
            def __init__(self, inner):
                self._inner = inner
                self.root = str(inner.root)

            def get(self, task_id):
                return self._inner.get(task_id)

            def compare_and_update(self, task_id, *, expected, **changes):
                return self._inner.compare_and_update(task_id, expected=expected, **changes)

        fake_store = NonPathStore(self.store)
        raw = _codex_event_stream('not json output')
        task = self.store.get(self.task_id)
        run_id = task['run_id']
        digest = task['task_binding']['contract_digest']

        def runner(**_kw):
            return review_dispatch._parse_codex_review(
                raw, task_id=self.task_id, run_id=run_id,
                contract_digest=digest, head=HEAD)

        with patch.object(task_submission_cli, '_screen_text',
                          return_value=SCREENED_EXCERPT), \
                self.assertRaises(LLMToolError) as raised:
            self._invoke_refusal(runner=runner, store=fake_store)

        exc = raised.exception
        self.assertEqual(exc.review_failure_reason, 'VERDICT_NOT_JSON')
        self.assertIsNone(exc.review_refusal['receipt_path'])
        self.assertFalse(self.receipt_dir.exists())

    def test_refusal_without_fixed_failure_reason_writes_no_receipt(self):
        moved_head = 'f' * 40
        preflight_first = (self.task_id, self.executor, HEAD, 'd' * 40, 'codex-reviewer')
        preflight_moved = (self.task_id, self.executor, moved_head, 'd' * 40, 'codex-reviewer')
        with patch.object(review_dispatch, '_preflight', side_effect=[preflight_first, preflight_moved]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=self.reviewer), \
                self.assertRaises(LLMToolError) as raised:
            review_dispatch.dispatch_review(
                store=self.store, task_id=self.task_id, executor_task='executor-d6',
                pr_number=42, version=1, github_get=_no_rule_files_github_get(),
                create_d6=lambda **_: None,
                bind_session=lambda **_: None, prompt_renderer=lambda *_: 'prompt')

        exc = raised.exception
        self.assertEqual(exc.review_dispatch_code, 'REVIEW_PROMPT_PR_HEAD_MISMATCH')
        self.assertIsNone(getattr(exc, 'review_failure_reason', None))
        self.assertFalse(hasattr(exc, 'review_refusal'))
        self.assertFalse(self.receipt_dir.exists())


class CodexQuotaRecordingTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.quota_file = self.home / '.local' / 'state' / 'llmtool' / 'codex-quota.json'

    def tearDown(self):
        self.temp.cleanup()

    def _dispatch(self, stdout_bytes):
        result = SimpleNamespace(returncode=0, stdout=stdout_bytes, stderr=b'')
        with patch.dict(review_dispatch.os.environ, {'HOME': str(self.home)}), \
                patch.object(review_dispatch.shutil, 'which', return_value='/bin/codex'), \
                patch.object(review_dispatch.subprocess, 'run', return_value=result):
            return review_dispatch._dispatch_codex(
                reviewer_root='/repo/reviewer-d6', prompt='review prompt',
                task={'task_id': TASK, 'run_id': 'c' * 32,
                      'task_binding': {'contract_digest': 'd' * 64}}, head=HEAD)

    def test_figures_recorded_to_quota_file(self):
        rate_limits_event = {
            'type': 'rate_limits',
            'rate_limits': {
                'primary': {
                    'used_percent': 12.5,
                    'window_minutes': 60,
                    'resets_at': 1700000000,
                },
                'secondary': {
                    'used_percent': 3.0,
                    'window_minutes': 10080,
                    'resets_at': 1700604800,
                },
            },
        }
        stdout = _codex_stream_with_events(rate_limits_event)
        res = self._dispatch(stdout)
        self.assertEqual(res['verdict'], 'PASS')
        self.assertTrue(self.quota_file.exists())
        self.assertEqual(stat.S_IMODE(self.quota_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.quota_file.parent.stat().st_mode), 0o700)

        data = json.loads(self.quota_file.read_text(encoding='utf-8'))
        self.assertEqual(data['schema_version'], 1)
        self.assertIsInstance(data['read_time'], int)
        self.assertEqual(data['primary'], {
            'used_percent': 12.5,
            'window_minutes': 60,
            'resets_at': 1700000000,
        })
        self.assertEqual(data['secondary'], {
            'used_percent': 3.0,
            'window_minutes': 10080,
            'resets_at': 1700604800,
        })

    def test_newest_rate_limits_kept(self):
        first_event = {
            'type': 'rate_limits',
            'rate_limits': {
                'primary': {
                    'used_percent': 10.0,
                    'window_minutes': 60,
                    'resets_at': 1700000000,
                },
            },
        }
        second_event = {
            'type': 'rate_limits',
            'rate_limits': {
                'primary': {
                    'used_percent': 25.5,
                    'window_minutes': 60,
                    'resets_at': 1700002000,
                },
                'secondary': {
                    'used_percent': 5.0,
                    'window_minutes': 10080,
                    'resets_at': 1700605000,
                },
            },
        }
        stdout = _codex_stream_with_events(first_event, second_event)
        res = self._dispatch(stdout)
        self.assertEqual(res['verdict'], 'PASS')
        data = json.loads(self.quota_file.read_text(encoding='utf-8'))
        self.assertEqual(data['primary']['used_percent'], 25.5)
        self.assertEqual(data['primary']['resets_at'], 1700002000)
        self.assertEqual(data['secondary']['used_percent'], 5.0)

    def test_no_event_no_write(self):
        stdout = _codex_stream_with_events()
        res = self._dispatch(stdout)
        self.assertEqual(res['verdict'], 'PASS')
        self.assertFalse(self.quota_file.exists())

    def test_extra_fields_dropped(self):
        event_with_extra = {
            'type': 'rate_limits',
            'rate_limits': {
                'primary': {
                    'used_percent': 45.0,
                    'window_minutes': 60,
                    'resets_at': 1700001000,
                    'extra_label': 'drop',
                    'count': 99,
                },
                'secondary': {
                    'used_percent': 10.0,
                    'window_minutes': 10080,
                    'resets_at': 1700605000,
                    'note': 'ignore',
                },
                'top_level_flag': 'ignore_me',
            },
        }
        stdout = _codex_stream_with_events(event_with_extra)
        res = self._dispatch(stdout)
        self.assertEqual(res['verdict'], 'PASS')
        data = json.loads(self.quota_file.read_text(encoding='utf-8'))
        self.assertEqual(set(data.keys()), {'schema_version', 'read_time', 'primary', 'secondary'})
        self.assertEqual(set(data['primary'].keys()), {'used_percent', 'window_minutes', 'resets_at'})
        self.assertEqual(set(data['secondary'].keys()), {'used_percent', 'window_minutes', 'resets_at'})
        self.assertEqual(data['primary']['used_percent'], 45.0)
        self.assertEqual(data['primary']['window_minutes'], 60)
        self.assertEqual(data['primary']['resets_at'], 1700001000)

    def test_non_numeric_fields_ignored_and_malformed_quota_no_write(self):
        event_non_numeric = {
            'type': 'rate_limits',
            'rate_limits': {
                'primary': {
                    'used_percent': 'not_a_number',
                    'window_minutes': 60,
                    'resets_at': 1700001000,
                },
            },
        }
        stdout = _codex_stream_with_events(event_non_numeric)
        res = self._dispatch(stdout)
        self.assertEqual(res['verdict'], 'PASS')
        data = json.loads(self.quota_file.read_text(encoding='utf-8'))
        self.assertEqual(data['primary'], {'window_minutes': 60, 'resets_at': 1700001000})

        # When rate_limits is completely malformed:
        malformed_event = {'type': 'rate_limits', 'rate_limits': 'not_a_dict'}
        stdout_malformed = _codex_stream_with_events(malformed_event)
        self.quota_file.unlink()
        res_malformed = self._dispatch(stdout_malformed)
        self.assertEqual(res_malformed['verdict'], 'PASS')
        self.assertFalse(self.quota_file.exists())

    def test_write_failure_leaves_result_unchanged(self):
        rate_limits_event = {
            'type': 'rate_limits',
            'rate_limits': {
                'primary': {'used_percent': 10.0, 'window_minutes': 60, 'resets_at': 1700000000},
            },
        }
        stdout = _codex_stream_with_events(rate_limits_event)
        with patch.object(review_dispatch, '_write_codex_quota', side_effect=OSError('disk full')):
            res = self._dispatch(stdout)
        self.assertEqual(res['verdict'], 'PASS')
        self.assertFalse(self.quota_file.exists())

    def test_symlink_path_or_parent_gives_no_write(self):
        rate_limits_event = {
            'type': 'rate_limits',
            'rate_limits': {
                'primary': {'used_percent': 10.0, 'window_minutes': 60, 'resets_at': 1700000000},
            },
        }
        stdout = _codex_stream_with_events(rate_limits_event)

        # 1. Parent directory is a symlink
        fake_target = self.home / 'other_target'
        fake_target.mkdir(parents=True, exist_ok=True)
        self.quota_file.parent.parent.mkdir(parents=True, exist_ok=True)
        self.quota_file.parent.symlink_to(fake_target)

        res = self._dispatch(stdout)
        self.assertEqual(res['verdict'], 'PASS')
        self.assertEqual(list(fake_target.iterdir()), [])

        # Clean up symlink
        self.quota_file.parent.unlink()
        self.quota_file.parent.mkdir(parents=True, exist_ok=True)

        # 2. Target file is a symlink
        dummy_target = self.home / 'dummy_target.json'
        dummy_target.write_text('{}', encoding='utf-8')
        self.quota_file.symlink_to(dummy_target)

        res2 = self._dispatch(stdout)
        self.assertEqual(res2['verdict'], 'PASS')
        self.assertEqual(dummy_target.read_text(encoding='utf-8'), '{}')

    def test_parent_owned_by_different_user_gives_no_write(self):
        rate_limits_event = {
            'type': 'rate_limits',
            'rate_limits': {
                'primary': {'used_percent': 10.0, 'window_minutes': 60, 'resets_at': 1700000000},
            },
        }
        stdout = _codex_stream_with_events(rate_limits_event)
        self.quota_file.parent.mkdir(parents=True, exist_ok=True)
        real_stat = Path.stat

        # Accept every argument the real Path.stat accepts: Python 3.10 added
        # follow_symlinks, and Path.lstat on 3.13 calls stat with it.
        def fake_stat(path_obj, *args, **kwargs):
            st = real_stat(path_obj, *args, **kwargs)
            if path_obj == self.quota_file.parent:
                return SimpleNamespace(
                    st_mode=st.st_mode,
                    st_uid=os.getuid() + 999 if hasattr(os, 'getuid') else 9999,
                )
            return st

        with patch.object(Path, 'stat', fake_stat):
            res = self._dispatch(stdout)
        self.assertEqual(res['verdict'], 'PASS')
        self.assertFalse(self.quota_file.exists())


AGY_REVIEW_MODEL = _ROLES['agy-reviewer']['allowed_models'][0]


def _agy_verdict_text(*, verdict='PASS', version=1, head=HEAD, task_id=TASK,
                      run_id='c' * 32, contract='d' * 64, actor='AGY'):
    marker_status = 'PASS' if verdict == 'PASS' else 'FIX'
    displayed = 'PASS' if verdict == 'PASS' else 'FAIL'
    lines = [
        f'<!-- activity: type=review_verdict actor={actor} target=PM '
        f'status={marker_status} -->',
        f'Verdict: {displayed} | Version: v{version} | HEAD: {head}',
        f'LLMTOOL-REVIEW-BINDING v1 task={task_id} run={run_id} '
        f'contract={contract} head={head}',
    ]
    if verdict == 'PASS':
        lines.append('FORMAL SECURITY/FUNCTIONAL/QA ACCEPT')
    return '\n'.join(lines)


def _agy_cli_reply(review_text, *, verdict='PASS', status='SUCCESS',
                   conversation='b1a52cb7-9a55-4525-98f2-951ac2eacd4e',
                   usage=None, head=HEAD):
    if usage is None:
        usage = {'input_tokens': 100, 'output_tokens': 20, 'total_tokens': 120,
                 'thinking_tokens': 0, 'cache_read_tokens': 0}
    return json.dumps({
        'conversation_id': conversation, 'status': status,
        'response': json.dumps({
            'task_id': TASK, 'run_id': 'c' * 32, 'head': head,
            'verdict': verdict, 'review': review_text}),
        'usage': usage}).encode('utf-8')


class AgyReviewerTests(unittest.TestCase):
    """#1019: the AGY formal Reviewer route (model claude-sonnet-5-5-medium)."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        environment = patch.dict(os.environ, {
            'XDG_CONFIG_HOME': str(Path(temp.name).resolve() / '.config')})
        environment.start()
        self.addCleanup(environment.stop)

    def _task(self, family='codex'):
        return {'task_id': TASK, 'run_id': 'c' * 32,
                'task_binding': {'contract_digest': 'd' * 64},
                'developer': {'provider_profile': family}}

    def test_explicit_selection_is_cross_family_only(self):
        for family, allowed in (('codex', True), ('gw-agent', True),
                                ('claude', False)):
            task = self._task(family)
            with self.subTest(family=family), patch.object(
                    review_dispatch.worker_dispatch, 'evaluate',
                    return_value=SimpleNamespace(allowed=True, reason_code='PAUSED')):
                if allowed:
                    self.assertEqual(
                        review_dispatch._select_reviewer(task, 'agy-reviewer'),
                        'agy-reviewer')
                else:
                    with self.assertRaises(LLMToolError) as raised:
                        review_dispatch._select_reviewer(task, 'agy-reviewer')
                    self.assertEqual(raised.exception.review_dispatch_code,
                                     'REVIEWER_SAME_FAMILY')

    def test_implicit_selection_follows_only_the_policy_order(self):
        # #1019: an author route with no formal_reviewer_by_author_route entry.
        task = self._task('opencode')
        with patch.object(review_dispatch.worker_dispatch, 'evaluate',
                          return_value=SimpleNamespace(
                              allowed=True, reason_code='OWNER_POLICY_ALLOWED')):
            # The shipped formal_reviewer_order does not name agy-reviewer, so
            # an implicit selection keeps its existing default.
            self.assertEqual(review_dispatch._select_reviewer(task), 'codex-reviewer')
        # agy-reviewer is explicit-only (AGENTS.md): even a policy order that
        # lists it first never makes it an implicit choice, so the next
        # eligible key is selected.
        with patch.object(review_dispatch.repair_policy, 'formal_reviewer_order',
                          return_value=['agy-reviewer', 'codex-reviewer']), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(
                                 allowed=True, reason_code='OWNER_POLICY_ALLOWED')):
            self.assertEqual(review_dispatch._select_reviewer(task), 'codex-reviewer')

    def test_paused_row_refuses_the_route(self):
        with patch.object(review_dispatch.worker_dispatch, 'evaluate',
                          return_value=SimpleNamespace(allowed=False,
                                                       reason_code='OWNER_PAUSED')):
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch._select_reviewer(self._task('codex'), 'agy-reviewer')
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEWER_NOT_ALLOWED')

    def test_parser_accepts_one_bound_structured_pass(self):
        parsed = review_dispatch._parse_agy_review(
            _agy_cli_reply(_agy_verdict_text()),
            task=self._task('codex'), head=HEAD, version=1)
        self.assertEqual(parsed['verdict'], 'PASS')
        self.assertEqual(parsed['thread_id'], 'b1a52cb7-9a55-4525-98f2-951ac2eacd4e')
        self.assertEqual(parsed['usage']['prompt_tokens'], 100)

    def test_parser_refuses_a_claude_authored_task(self):
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_agy_review(
                _agy_cli_reply(_agy_verdict_text()),
                task=self._task('claude'), head=HEAD, version=1)
        self.assertEqual(getattr(raised.exception, 'review_failure_reason', None),
                         'REVIEW_CLASSIFIER_REJECTED')

    def test_parser_requires_the_agy_marker(self):
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_agy_review(
                _agy_cli_reply(_agy_verdict_text(actor='Claude')),
                task=self._task('codex'), head=HEAD, version=1)
        self.assertEqual(getattr(raised.exception, 'review_failure_reason', None),
                         'REVIEW_HEADER_MISMATCH')

    def test_parser_reports_binding_mismatch_keys_only(self):
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_agy_review(
                _agy_cli_reply(_agy_verdict_text(), head='e' * 40),
                task=self._task('codex'), head=HEAD, version=1)
        self.assertEqual(getattr(raised.exception, 'review_failure_reason', None),
                         'VERDICT_BINDING_MISMATCH')
        self.assertEqual(getattr(raised.exception, 'review_binding_mismatch_keys', None),
                         ('head',))

    def test_parser_refuses_prose_and_failed_status(self):
        prose = json.dumps({'conversation_id': 'b1a52cb7-9a55-4525-98f2-951ac2eacd4e',
                            'status': 'SUCCESS', 'response': 'Here is my review: {}'})
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_agy_review(
                prose.encode('utf-8'), task=self._task('codex'), head=HEAD, version=1)
        self.assertEqual(getattr(raised.exception, 'review_failure_reason', None),
                         'VERDICT_NOT_JSON')
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_agy_review(
                _agy_cli_reply(_agy_verdict_text(), status='RESOURCE_EXHAUSTED'),
                task=self._task('codex'), head=HEAD, version=1)
        self.assertEqual(getattr(raised.exception, 'review_failure_reason', None),
                         'NO_FINAL_MESSAGE')

    def _dispatch(self, *, requested_model=AGY_REVIEW_MODEL, logged_model=None,
                  review_text=None):
        review_text = review_text or _agy_verdict_text()
        seen = {}

        def fake_run(argv, **kwargs):
            seen['argv'] = argv
            log_index = argv.index('--log-file') + 1
            Path(argv[log_index]).write_text(
                'model_resolver: Resolving model '
                + (logged_model or requested_model) + '\n', encoding='utf-8')
            return SimpleNamespace(returncode=0,
                                   stdout=_agy_cli_reply(review_text),
                                   stderr=b'')

        with patch.object(review_dispatch.shutil, 'which', return_value='/fake/agy'), \
                patch.object(review_dispatch.developer_routes, 'role_timeout',
                             return_value=60), \
                patch.object(review_dispatch.subprocess, 'run', side_effect=fake_run):
            parsed = review_dispatch._dispatch_agy(
                reviewer_root='/repo/reviewer-d6', prompt='review this',
                task=self._task('codex'), head=HEAD, version=1,
                model=requested_model, effort='medium')
        return parsed, seen['argv']

    def test_dispatch_runs_agy_read_only_with_the_role_model(self):
        parsed, argv = self._dispatch()
        self.assertEqual(parsed['verdict'], 'PASS')
        for flag in ('--sandbox', '--mode', 'plan', '--output-format', 'json'):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index('--mode') + 1], 'plan')
        self.assertEqual(argv[argv.index('--model') + 1], AGY_REVIEW_MODEL)
        self.assertEqual(argv[argv.index('--effort') + 1], 'medium')

    def test_dispatch_refuses_a_model_it_cannot_verify(self):
        with self.assertRaises(LLMToolError) as raised:
            self._dispatch(logged_model='gemini-4-hydrogen-medium')
        self.assertEqual(raised.exception.review_dispatch_code,
                         'REVIEWER_MODEL_MISMATCH')

    def test_dispatch_refuses_a_reply_without_model_evidence(self):
        with patch.object(review_dispatch.shutil, 'which', return_value='/fake/agy'), \
                patch.object(review_dispatch.developer_routes, 'role_timeout',
                             return_value=60), \
                patch.object(review_dispatch.subprocess, 'run',
                             return_value=SimpleNamespace(
                                 returncode=0,
                                 stdout=_agy_cli_reply(_agy_verdict_text()),
                                 stderr=b'')):
            with self.assertRaises(LLMToolError) as raised:
                review_dispatch._dispatch_agy(
                    reviewer_root='/repo/reviewer-d6', prompt='review this',
                    task=self._task('codex'), head=HEAD, version=1,
                    model=AGY_REVIEW_MODEL, effort='medium')
        self.assertEqual(raised.exception.review_dispatch_code,
                         'REVIEWER_MODEL_UNVERIFIED')

    def test_completed_claim_passes_the_merge_gate_selection(self):
        from llmtool import task_advance
        claim = {'pr': 42, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                 'review_kind': 'formal',
                 'review_result': {'verdict': 'PASS',
                                   'review_text': _agy_verdict_text()}}
        record = {'review_dispatch_claim': [claim]}
        self.assertTrue(task_advance._completed_codex_claim(claim))
        self.assertIs(task_advance._completed_codex_pass_claim(record, 42, HEAD), claim)

    def test_review_repair_attributes_an_agy_verdict_to_its_own_route(self):
        from llmtool import review_repair
        claim = {'state': 'COMPLETED',
                 'review_result': {'review_text': _agy_verdict_text(verdict='FIX')}}
        self.assertEqual(review_repair.claim_reviewer(claim), 'agy-reviewer')

    def test_review_result_classifies_a_bound_agy_pass(self):
        comment = {'id': 5, 'body': _agy_verdict_text(),
                   'created_at': '2026-11-28T10:00:00Z'}
        task = self._task('gw-agent')
        verdict = review_result._comment_verdict(comment, head=HEAD, version=1,
                                                 task=task)
        self.assertEqual(verdict[2], 'REVIEW_PASS')
        task['developer'] = {'provider_profile': 'claude'}
        self.assertIsNone(review_result._comment_verdict(
            comment, head=HEAD, version=1, task=task))

    def test_dispatch_review_records_a_completed_agy_claim(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = DurableFakeStore(Path(temp.name) / 'task.json')
        store.data.update({'developer': {'provider_profile': 'codex'},
                           'run_id': 'c' * 32,
                           'task_binding': {'contract_digest': 'd' * 64}})
        executor = SimpleNamespace(root='/repo/worktree', common_dir='/repo/.git')
        preflight = (TASK, executor, HEAD, 'd' * 40, 'agy-reviewer')
        created, bound, runner_args = [], [], []

        def run_agy(**kwargs):
            runner_args.append(kwargs)
            return {'thread_id': 'b1a52cb7-9a55-4525-98f2-951ac2eacd4e',
                    'review_text': _agy_verdict_text(), 'verdict': 'PASS'}

        gate = SimpleNamespace(allowed=True, reason_code='OWNER_POLICY_ALLOWED')
        reviewer = SimpleNamespace(root='/repo/reviewer-d6')
        with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate', return_value=gate), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             return_value={'provider': 'agy', 'source': 'roles',
                                           'model': AGY_REVIEW_MODEL, 'effort': None,
                                           'config_dir': None, 'account': None}), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=reviewer):
            result = review_dispatch.dispatch_review(
                store=store, task_id=TASK, executor_task='executor-d6',
                pr_number=42, version=1, github_get=_no_rule_files_github_get(),
                create_d6=lambda **kw: created.append(kw),
                dispatch_session=lambda **kw: self.fail('Claude bridge used'),
                bind_session=lambda **kw: bound.append(kw),
                prompt_renderer=lambda *_: 'bound prompt', agy_runner=run_agy)
        claim = store.get(TASK)['review_dispatch_claim'][0]
        self.assertEqual(claim['state'], 'COMPLETED')
        self.assertEqual(claim['account_mode'], 'ROLES')
        self.assertEqual(claim['native_session_id'],
                         'b1a52cb7-9a55-4525-98f2-951ac2eacd4e')
        self.assertEqual(claim['review_result']['verdict'], 'PASS')
        self.assertEqual(claim['review_result']['review_text'], _agy_verdict_text())
        self.assertEqual(created[0]['reviewer_key'], 'agy-reviewer')
        self.assertEqual(result['verdict'], 'PASS')
        self.assertEqual(result['review_text'], _agy_verdict_text())
        self.assertEqual(bound[0]['session_id'], 'b1a52cb7-9a55-4525-98f2-951ac2eacd4e')
        self.assertEqual(runner_args[0]['model'], AGY_REVIEW_MODEL)


if __name__ == '__main__':
    unittest.main()
