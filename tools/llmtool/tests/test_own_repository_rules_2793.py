"""Tests that Reviewer and AI Debug rule prefixes always come from llmtool's own repo."""

import hashlib
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from unittest.mock import patch

import review_trust_fixture
import test_high_debug_cards as debug_cards_fixtures
import test_review_dispatch_cards as review_cards_fixtures

from llmtool import (
    high_debug,
    own_repository_rules,
    review_dispatch,
    skill_manifest,
    task_advance,
    task_completion,
    trust,
)
from llmtool.errors import LLMToolError
from llmtool.trust import TrustConfig, TrustError

OWN_SLUG = 'example/own-llmtool'
PROJECT_SLUG = 'example/selected-project'

CORE = skill_manifest.COMMON_CORE_CARD_PATH
REVIEWER = skill_manifest.REVIEWER_CARD_PATH
REVIEW_CHANGE = skill_manifest.REVIEW_CHANGE_SKILL_PATH
VERDICT = skill_manifest.FORMAL_VERDICT_PATH
DEBUG = skill_manifest.DEBUG_CARD_PATH
PROCEDURE = skill_manifest.HIGH_DEBUG_REPORT_PATH

OWN_CARDS = {
    CORE: b'# Synthetic common core from llmtool own repo\n',
    REVIEWER: b'# Synthetic Reviewer card from llmtool own repo\n',
    REVIEW_CHANGE: b'# Synthetic review-change skill from llmtool own repo\n',
    VERDICT: b'# Synthetic formal verdict format from llmtool own repo\n',
    DEBUG: b'# Synthetic Debug card from llmtool own repo\n',
    PROCEDURE: b'# Synthetic report procedure from llmtool own repo\n',
}

PROJECT_CARDS = {
    CORE: b'# Synthetic common core from selected project\n',
    REVIEWER: b'# Synthetic Reviewer card from selected project\n',
    REVIEW_CHANGE: b'# Synthetic review-change skill from selected project\n',
    VERDICT: b'# Synthetic formal verdict format from selected project\n',
    DEBUG: b'# Synthetic Debug card from selected project\n',
    PROCEDURE: b'# Synthetic report procedure from selected project\n',
}


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _git(root, *args):
    result = subprocess.run(
        ['git', '-C', str(root), '-c', 'user.name=t', '-c', 'user.email=t@e',
         '-c', 'commit.gpgsign=false', *args],
        check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return result.stdout.decode('utf-8').strip()


def _make_repo(path, cards, origin_url):
    subprocess.run(['git', 'init', '-q', str(path)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _git(path, 'remote', 'add', 'origin', origin_url)
    for rel, data in cards.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    _git(path, 'add', '-A')
    _git(path, 'commit', '-q', '--allow-empty', '-m', 'main')
    sha = _git(path, 'rev-parse', 'HEAD')
    _git(path, 'update-ref', 'refs/remotes/origin/main', sha)
    return sha


def _own_trust(own_root, tmp):
    return TrustConfig(
        schema_version=1,
        canonical_root=str(own_root),
        workspace_root=str(tmp / 'workspace'),
        tasks_root=str(tmp / 'workspace' / 'tasks'),
        repository={'slug': OWN_SLUG,
                    'allowed_origins': (f'https://github.com/{OWN_SLUG}.git',)},
        ci_trust=None,
        tools={'git': None, 'gh_path': None, 'lsof': None},
        sha256='0' * 64,
        binding_sha256='1' * 64,
    )


def _main_ref_response(sha):
    return {'ref': 'refs/heads/main', 'object': {'type': 'commit', 'sha': sha}}


class OwnRepositoryRulesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        self.own_root = self.tmp / 'own-repo'
        self.project_root = self.tmp / 'project-repo'
        self.own_sha = _make_repo(
            self.own_root, OWN_CARDS, f'https://github.com/{OWN_SLUG}.git')
        self.project_sha = _make_repo(
            self.project_root, PROJECT_CARDS, f'https://github.com/{PROJECT_SLUG}.git')
        # Add an extra card-shaped file only in the project checkout working tree.
        (self.project_root / REVIEWER).write_bytes(b'# Uncommitted project Reviewer override\n')
        (self.project_root / DEBUG).write_bytes(b'# Uncommitted project Debug override\n')
        self.own_cfg = _own_trust(self.own_root, self.tmp)
        env_patch = patch.dict(os.environ)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop(trust.PROJECT_ENV, None)

    def _expected_review(self, root, sha):
        built = skill_manifest.build_review_cards(str(root), sha)
        prefix = (review_dispatch._REVIEW_RULES_HEADER +
                  skill_manifest.role_card_prefix(built) +
                  review_dispatch._REVIEW_RULES_FOOTER)
        return prefix, hashlib.sha256(prefix.encode('utf-8')).hexdigest()

    def _expected_debug(self, root, sha):
        built = skill_manifest.build_debug_cards(str(root), sha)
        prefix = (high_debug._DEBUG_RULES_HEADER +
                  skill_manifest.role_card_prefix(built) +
                  high_debug._DEBUG_RULES_FOOTER)
        return prefix, hashlib.sha256(prefix.encode('utf-8')).hexdigest()

    def _dispatch_review(self, repo_root, reviewer_key, store):
        executor = SimpleNamespace(root=str(repo_root), common_dir=str(repo_root / '.git'))
        selected = os.environ.get(trust.PROJECT_ENV)
        selected_trust = mock.Mock(side_effect=AssertionError('no project selected'))
        if selected is not None:
            # #2793: with a project selected, the review runs only from that
            # project's own worktree record, which is checked before the rules;
            # the record here agrees so the rules check is what is exercised.
            from llmtool.task_completion_part2 import PROJECT_NO_ENVIRONMENT
            executor.project_id = selected
            executor.llmtool_environment = PROJECT_NO_ENVIRONMENT
            store.data.update(project_id=selected,
                              published_pr=dict(pr=42, head_sha=review_cards_fixtures.HEAD))
            selected_trust = mock.Mock(return_value=SimpleNamespace(
                project_id=selected, canonical_root=str(repo_root), sha256='a' * 64,
                data_class='INTERNAL', allowed_providers=('claude', 'codex')))
        project = task_advance.ProjectMode(
            selected, PROJECT_SLUG, [f'https://github.com/{PROJECT_SLUG}.git'],
            str(repo_root), 'main', {'pull_request_write': True}, trust_digest='a' * 64)
        read_pr = review_cards_fixtures.dispatch_fixtures._no_rule_files_github_get(
            pr_number=42, head=review_cards_fixtures.HEAD)
        preflight = (review_cards_fixtures.TASK, executor,
                     review_cards_fixtures.HEAD, 'f' * 40, reviewer_key)
        roles = {
            'reviewer': {'config_dir': '/private/test-reviewer-account', 'source': 'roles',
                         'model': review_cards_fixtures.CLAUDE_REVIEW_MODEL},
            'codex-reviewer': {'config_dir': None, 'source': 'builtin',
                               'model': review_cards_fixtures.CODEX_REVIEW_MODEL},
        }
        create, send, bind, runner, renderer = (mock.Mock() for _ in range(5))
        with patch.object(review_dispatch, '_preflight', side_effect=[preflight, preflight]), \
                patch.object(task_advance, '_load_project', return_value=project), \
                patch.object(task_advance._ProjectReview, 'get', side_effect=read_pr), \
                patch.object(review_dispatch.trust, 'load_trust', selected_trust), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True, reason_code='')), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value='reviewer-user'), \
                patch.object(review_dispatch.role_config, 'resolve_role',
                             side_effect=lambda role: roles[role]), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=SimpleNamespace(root=str(self.tmp / 'reviewer'))):
            try:
                review_dispatch.dispatch_review(
                    store=store, task_id=review_cards_fixtures.TASK,
                    executor_task='executor-d6', pr_number=42,
                    version=1, reviewer=reviewer_key,
                    github_get=read_pr,
                    create_d6=create, dispatch_session=send, bind_session=bind,
                    codex_runner=runner, prompt_renderer=renderer)
                code = None
            except LLMToolError as exc:
                code = exc.review_dispatch_code
        return code, (create, send, bind, runner, renderer)

    def _run_debug(self, repo_root, store):
        registration = SimpleNamespace(
            result_sha='a' * 40, root=str(repo_root),
            common_dir=str(repo_root / '.git'))
        create, runner = mock.Mock(), mock.Mock()
        resolve = (lambda role: {'role': role, 'source': 'roles', 'account': 'acct',
                                 'config_dir': '/safe/claude', 'provider': 'claude'})
        with patch.object(high_debug, '_post_github_record', return_value=True), \
                patch.object(high_debug.task_store, 'default_root',
                             return_value=self.tmp / 'tasks'), \
                patch.object(high_debug.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True)), \
                patch.object(high_debug.role_config, 'resolve_role', side_effect=resolve), \
                patch.object(high_debug.task_completion, 'collect_git_snapshot',
                             return_value=SimpleNamespace(head='a' * 40)), \
                redirect_stdout(StringIO()):
            try:
                high_debug.run_high_debug(
                    store=store, task_id=debug_cards_fixtures.TASK_ID,
                    executor_task='executor', pr_number=17,
                    family='family', failed_corrections=2,
                    runner=runner, create_d6=create, repo_root=str(repo_root),
                    read_registration=lambda *_args, **_kwargs: registration,
                    route='codex')
                code = None
            except LLMToolError as exc:
                code = exc.high_debug_code
        return code, (create, runner)

    def test_no_project_selected_matches_main_for_both_roles(self):
        expected_review = self._expected_review(self.own_root, self.own_sha)
        expected_debug = self._expected_debug(self.own_root, self.own_sha)
        with patch.object(own_repository_rules, 'load_own_repository_trust') as load_own, \
                patch.object(task_completion, 'read_authenticated_main_sha',
                             return_value=self.own_sha) as read_main, \
                patch.object(task_completion, 'ensure_main_commit',
                             return_value=True) as ensure:
            self.assertEqual(review_dispatch._review_rules(str(self.own_root)), expected_review)
            self.assertEqual(high_debug._debug_rules(str(self.own_root)), expected_debug)
        load_own.assert_not_called()
        self.assertEqual(read_main.call_count, 2)
        self.assertEqual(ensure.call_args_list, [
            mock.call(str(self.own_root), self.own_sha),
            mock.call(str(self.own_root), self.own_sha),
        ])

    def test_selected_project_uses_own_repo_and_ignores_project_repo_and_checkout(self):
        os.environ[trust.PROJECT_ENV] = 'alpha'
        expected_review = self._expected_review(self.own_root, self.own_sha)
        expected_debug = self._expected_debug(self.own_root, self.own_sha)
        github_calls = []

        def fake_github_get(path, *, _slug=None):
            github_calls.append((path, _slug))
            self.assertEqual(path, 'git/ref/heads/main')
            self.assertEqual(_slug, OWN_SLUG)
            return _main_ref_response(self.own_sha)

        with patch.object(own_repository_rules, 'load_own_repository_trust',
                          return_value=self.own_cfg), \
                patch.object(task_completion, '_trusted_slug',
                             side_effect=AssertionError('project slug must not be asked')), \
                patch.object(task_completion, 'read_authenticated_main_sha',
                             side_effect=AssertionError('project main must not be asked')), \
                patch.object(task_completion, '_github_get', side_effect=fake_github_get), \
                patch.object(task_completion, 'ensure_main_commit',
                             return_value=True) as ensure:
            review_prefix, review_digest = review_dispatch._review_rules(str(self.project_root))
            debug_prefix, debug_digest = high_debug._debug_rules(str(self.project_root))

        self.assertEqual((review_prefix, review_digest), expected_review)
        self.assertEqual((debug_prefix, debug_digest), expected_debug)
        self.assertNotIn('selected project', review_prefix)
        self.assertNotIn('Uncommitted project', review_prefix)
        self.assertNotIn('selected project', debug_prefix)
        self.assertNotIn('Uncommitted project', debug_prefix)
        self.assertEqual(github_calls, [
            ('git/ref/heads/main', OWN_SLUG),
            ('git/ref/heads/main', OWN_SLUG),
        ])
        self.assertEqual(ensure.call_args_list, [
            mock.call(str(self.own_root), self.own_sha),
            mock.call(str(self.own_root), self.own_sha),
        ])

    def test_selected_project_refuses_when_own_repo_unreadable(self):
        os.environ[trust.PROJECT_ENV] = 'alpha'
        for name in ('own_trust_missing', 'own_github_unreadable', 'own_commit_absent'):
            with self.subTest(case=name):
                if name == 'own_trust_missing':
                    ctx = patch.object(
                        own_repository_rules, 'load_own_repository_trust',
                        side_effect=TrustError('TRUST_MISSING'))
                    ensure_val = True
                    get_effect = AssertionError('must not reach github')
                elif name == 'own_github_unreadable':
                    ctx = patch.object(
                        own_repository_rules, 'load_own_repository_trust',
                        return_value=self.own_cfg)
                    ensure_val = True
                    get_effect = LLMToolError('unreadable')
                else:
                    ctx = patch.object(
                        own_repository_rules, 'load_own_repository_trust',
                        return_value=self.own_cfg)
                    ensure_val = False
                    get_effect = _main_ref_response(self.own_sha)

                with ctx, \
                        patch.object(task_completion, '_github_get',
                                     side_effect=(get_effect if isinstance(get_effect, BaseException)
                                                  else None),
                                     return_value=(None if isinstance(get_effect, BaseException)
                                                   else get_effect)), \
                        patch.object(task_completion, 'ensure_main_commit',
                                     return_value=ensure_val):
                    for reviewer_key in ('claude-reviewer', 'codex-reviewer'):
                        r_store = review_cards_fixtures._Store()
                        code, steps = self._dispatch_review(
                            self.project_root, reviewer_key, r_store)
                        self.assertEqual(code, 'REVIEW_RULES_MAIN_UNREADABLE')
                        self.assertNotIn('review_dispatch_claim',
                                         r_store.get(review_cards_fixtures.TASK))
                        for step in steps:
                            step.assert_not_called()

                    d_store = debug_cards_fixtures._Store()
                    code, steps = self._run_debug(self.project_root, d_store)
                    self.assertEqual(code, 'HIGH_DEBUG_RULES_MAIN_UNREADABLE')
                    self.assertEqual(d_store.entries, [])
                    for step in steps:
                        step.assert_not_called()

    def test_other_main_reader_calls_github_without_slug_override(self):
        for selected in (None, 'alpha'):
            with self.subTest(selected=selected):
                if selected is None:
                    os.environ.pop(trust.PROJECT_ENV, None)
                else:
                    os.environ[trust.PROJECT_ENV] = selected
                with patch.object(task_completion, '_github_get',
                                  return_value=_main_ref_response(self.project_sha)) as get:
                    sha = task_completion.read_authenticated_main_sha()
                self.assertEqual(sha, self.project_sha)
                get.assert_called_once_with('git/ref/heads/main')


if __name__ == '__main__':
    unittest.main()
