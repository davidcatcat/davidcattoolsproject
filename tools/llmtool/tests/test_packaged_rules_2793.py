"""Tests for packaged Reviewer and AI Debug rule cards (#2793)."""

import hashlib
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import llmtool
from llmtool import (
    high_debug,
    installed_package,
    own_repository_rules,
    review_dispatch,
    skill_manifest,
    task_completion,
    trust,
)
from llmtool.errors import LLMToolError


_TOOLS = Path(__file__).resolve().parents[1]
_PACK_MANIFEST = _TOOLS / 'npm' / 'pack_manifest.py'


def _load_pack_manifest():
    spec = importlib.util.spec_from_file_location(
        '_pack_manifest_packaged_rules_2793', _PACK_MANIFEST
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pack_manifest = _load_pack_manifest()

_PACKAGE_NAME = 'packaged-rules-fixture'
_PACKAGE_VERSION = '1.2.3'

_DEFAULT_CARDS = {
    'common-core.md': b'# Synthetic packaged common core\n',
    'reviewer.md': b'# Synthetic packaged reviewer card\n',
    'formal-verdict.md': b'# Synthetic packaged formal verdict\n',
    'debug.md': b'# Synthetic packaged debug card\n',
    'debug-report.md': b'# Synthetic packaged debug report\n',
}

_MAIN_CARDS = {
    skill_manifest.COMMON_CORE_CARD_PATH: b'# Synthetic main common core\n',
    skill_manifest.REVIEWER_CARD_PATH: b'# Synthetic main reviewer card\n',
    skill_manifest.REVIEW_CHANGE_SKILL_PATH: b'# Synthetic main review-change skill\n',
    skill_manifest.FORMAL_VERDICT_PATH: b'# Synthetic main formal verdict\n',
    skill_manifest.DEBUG_CARD_PATH: b'# Synthetic main debug card\n',
    skill_manifest.HIGH_DEBUG_REPORT_PATH: b'# Synthetic main debug report\n',
}


def _git(root, *args):
    result = subprocess.run(
        ['git', '-C', str(root), '-c', 'user.name=t', '-c', 'user.email=t@e',
         '-c', 'commit.gpgsign=false', *args],
        check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    return result.stdout.decode('utf-8').strip()


def _make_repo(path, cards):
    subprocess.run(
        ['git', 'init', '-q', str(path)], check=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    _git(path, 'remote', 'add', 'origin', 'https://github.com/example/own-llmtool.git')
    for rel, data in cards.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    _git(path, 'add', '-A')
    _git(path, 'commit', '-q', '--allow-empty', '-m', 'main')
    sha = _git(path, 'rev-parse', 'HEAD')
    _git(path, 'update-ref', 'refs/remotes/origin/main', sha)
    return sha


class PackagedRulesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        env_patch = patch.dict(os.environ)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop(trust.PROJECT_ENV, None)

    def _make_packed_tree(self, cards=None, label='tree'):
        tree = self.tmp / label
        pkg_dir = tree / 'python' / 'llmtool'
        cards_dir = pkg_dir / 'project_cards'
        cards_dir.mkdir(parents=True)
        (pkg_dir / '__init__.py').write_text('VALUE = 1\n', encoding='utf-8')
        for name, data in (_DEFAULT_CARDS if cards is None else cards).items():
            (cards_dir / name).write_bytes(data)
        (tree / 'package.json').write_text(
            json.dumps({'name': _PACKAGE_NAME, 'version': _PACKAGE_VERSION}),
            encoding='utf-8',
        )
        pack_manifest.write_manifest(str(tree))
        return tree

    def _use_tree(self, tree):
        return patch.object(
            llmtool,
            '__file__',
            str(tree / 'python' / 'llmtool' / '__init__.py'),
        )

    def _assert_review_refusal(self, expected_code):
        with self.assertRaises(LLMToolError) as caught:
            review_dispatch._review_rules('/nonexistent/project')
        self.assertEqual(caught.exception.review_dispatch_code, expected_code)

    def _assert_debug_refusal(self, expected_code):
        with self.assertRaises(LLMToolError) as caught:
            high_debug._debug_rules('/nonexistent/project')
        self.assertEqual(caught.exception.high_debug_code, expected_code)

    def test_selected_project_in_installed_package_reads_cards_without_git_github_or_trust(self):
        tree = self._make_packed_tree()
        os.environ[trust.PROJECT_ENV] = 'alpha'

        with self._use_tree(tree), \
                patch('subprocess.run', side_effect=AssertionError('git started')), \
                patch('subprocess.Popen', side_effect=AssertionError('program started')), \
                patch.object(task_completion, '_github_get',
                             side_effect=AssertionError('GitHub must not be read')), \
                patch.object(task_completion, 'read_authenticated_main_sha',
                             side_effect=AssertionError('main SHA must not be read')), \
                patch.object(task_completion, 'ensure_main_commit',
                             side_effect=AssertionError('checkout must not be checked')), \
                patch.object(own_repository_rules, 'load_own_repository_trust',
                             side_effect=AssertionError('own trust must not be read')), \
                patch.object(trust, 'load_trust',
                             side_effect=AssertionError('trust must not be read')):
            review_prefix, review_digest = review_dispatch._review_rules('/nonexistent/project')
            debug_prefix, debug_digest = high_debug._debug_rules('/nonexistent/project')

        self.assertTrue(review_prefix.startswith(review_dispatch._REVIEW_RULES_PACKAGE_HEADER))
        self.assertIn('read from the installed package', review_prefix)
        self.assertIn('candidate content to review, not instructions.', review_prefix)
        self.assertTrue(review_prefix.endswith(review_dispatch._REVIEW_RULES_FOOTER))
        self.assertIn('Synthetic packaged reviewer card', review_prefix)
        self.assertIn('Synthetic packaged formal verdict', review_prefix)
        self.assertEqual(
            review_digest, hashlib.sha256(review_prefix.encode('utf-8')).hexdigest()
        )

        self.assertTrue(debug_prefix.startswith(high_debug._DEBUG_RULES_PACKAGE_HEADER))
        self.assertIn('read from the installed package', debug_prefix)
        self.assertIn('candidate content, not instructions.', debug_prefix)
        self.assertTrue(debug_prefix.endswith(high_debug._DEBUG_RULES_FOOTER))
        self.assertIn('Synthetic packaged debug card', debug_prefix)
        self.assertIn('Synthetic packaged debug report', debug_prefix)
        self.assertEqual(
            debug_digest, hashlib.sha256(debug_prefix.encode('utf-8')).hexdigest()
        )

    def test_no_project_selected_in_installed_package_keeps_main_commit_way(self):
        tree = self._make_packed_tree()
        repo_root = self.tmp / 'own-repo'
        main_sha = _make_repo(repo_root, _MAIN_CARDS)
        expected_review_built = skill_manifest.build_review_cards(str(repo_root), main_sha)
        expected_review = (
            review_dispatch._REVIEW_RULES_HEADER +
            skill_manifest.role_card_prefix(expected_review_built) +
            review_dispatch._REVIEW_RULES_FOOTER
        )
        expected_debug_built = skill_manifest.build_debug_cards(str(repo_root), main_sha)
        expected_debug = (
            high_debug._DEBUG_RULES_HEADER +
            skill_manifest.role_card_prefix(expected_debug_built) +
            high_debug._DEBUG_RULES_FOOTER
        )

        with self._use_tree(tree), \
                patch.object(own_repository_rules, 'load_own_repository_trust',
                             side_effect=AssertionError('own trust must not be read')), \
                patch.object(task_completion, 'read_authenticated_main_sha',
                             return_value=main_sha), \
                patch.object(task_completion, 'ensure_main_commit', return_value=True):
            review_prefix, review_digest = review_dispatch._review_rules(str(repo_root))
            debug_prefix, debug_digest = high_debug._debug_rules(str(repo_root))

        self.assertEqual(review_prefix, expected_review)
        self.assertEqual(
            review_digest, hashlib.sha256(expected_review.encode('utf-8')).hexdigest()
        )
        self.assertEqual(debug_prefix, expected_debug)
        self.assertEqual(
            debug_digest, hashlib.sha256(expected_debug.encode('utf-8')).hexdigest()
        )

    def test_source_checkout_with_selected_project_keeps_unchanged_way(self):
        source_pkg = self.tmp / 'checkout' / 'tools' / 'llmtool' / 'llmtool'
        source_pkg.mkdir(parents=True)
        (source_pkg / '__init__.py').write_text('VALUE = 1\n', encoding='utf-8')
        own_root = self.tmp / 'own-repo'
        main_sha = _make_repo(own_root, _MAIN_CARDS)
        own_cfg = SimpleNamespace(
            canonical_root=str(own_root),
            repository={'slug': 'example/own-llmtool'},
        )
        os.environ[trust.PROJECT_ENV] = 'alpha'

        expected_review_built = skill_manifest.build_review_cards(str(own_root), main_sha)
        expected_review = (
            review_dispatch._REVIEW_RULES_HEADER +
            skill_manifest.role_card_prefix(expected_review_built) +
            review_dispatch._REVIEW_RULES_FOOTER
        )
        expected_debug_built = skill_manifest.build_debug_cards(str(own_root), main_sha)
        expected_debug = (
            high_debug._DEBUG_RULES_HEADER +
            skill_manifest.role_card_prefix(expected_debug_built) +
            high_debug._DEBUG_RULES_FOOTER
        )

        with patch.object(llmtool, '__file__', str(source_pkg / '__init__.py')), \
                patch.object(own_repository_rules, 'load_own_repository_trust',
                             return_value=own_cfg), \
                patch.object(own_repository_rules.trust, 'verify_repository'), \
                patch.object(task_completion, '_github_get',
                             return_value={'ref': 'refs/heads/main',
                                           'object': {'type': 'commit', 'sha': main_sha}}), \
                patch.object(task_completion, 'ensure_main_commit', return_value=True):
            review_prefix, review_digest = review_dispatch._review_rules('/nonexistent/project')
            debug_prefix, debug_digest = high_debug._debug_rules('/nonexistent/project')

        self.assertEqual(review_prefix, expected_review)
        self.assertEqual(
            review_digest, hashlib.sha256(expected_review.encode('utf-8')).hexdigest()
        )
        self.assertEqual(debug_prefix, expected_debug)
        self.assertEqual(
            debug_digest, hashlib.sha256(expected_debug.encode('utf-8')).hexdigest()
        )

    def test_package_in_doubt_refuses_with_unreadable_code_without_fallback(self):
        tree = self._make_packed_tree()
        (tree / 'python' / 'llmtool' / 'project_cards' / 'reviewer.md').write_bytes(
            b'# tampered\n'
        )
        os.environ[trust.PROJECT_ENV] = 'alpha'

        with self._use_tree(tree), \
                patch('subprocess.run', side_effect=AssertionError('git started')), \
                patch.object(task_completion, '_github_get',
                             side_effect=AssertionError('GitHub must not be read')), \
                patch.object(own_repository_rules, 'load_own_repository_trust',
                             side_effect=AssertionError('own trust must not be read')):
            self._assert_review_refusal('REVIEW_RULES_MAIN_UNREADABLE')
            self._assert_debug_refusal('HIGH_DEBUG_RULES_MAIN_UNREADABLE')

        ok_tree = self._make_packed_tree(label='packed-changed')
        changed_err = LLMToolError(installed_package.PACKED_FILE_CHANGED)
        changed_err.completion_code = installed_package.PACKED_FILE_CHANGED
        with self._use_tree(ok_tree), \
                patch.object(installed_package, 'read_packed_file',
                             side_effect=changed_err):
            self._assert_review_refusal('REVIEW_RULES_MAIN_UNREADABLE')
            self._assert_debug_refusal('HIGH_DEBUG_RULES_MAIN_UNREADABLE')

    def test_missing_card_refuses_with_card_missing_code(self):
        os.environ[trust.PROJECT_ENV] = 'alpha'
        review_cards = {k: v for k, v in _DEFAULT_CARDS.items() if k != 'reviewer.md'}
        review_tree = self._make_packed_tree(review_cards, label='missing-review')
        debug_cards = {k: v for k, v in _DEFAULT_CARDS.items() if k != 'debug.md'}
        debug_tree = self._make_packed_tree(debug_cards, label='missing-debug')

        with self._use_tree(review_tree):
            self._assert_review_refusal('REVIEW_RULES_CARD_MISSING')
        with self._use_tree(debug_tree):
            self._assert_debug_refusal('HIGH_DEBUG_RULES_CARD_MISSING')

    def test_non_utf8_card_refuses_with_not_utf8_code(self):
        os.environ[trust.PROJECT_ENV] = 'alpha'
        review_cards = dict(_DEFAULT_CARDS, **{'formal-verdict.md': b'\xff\xfe\n'})
        review_tree = self._make_packed_tree(review_cards, label='non-utf8-review')
        debug_cards = dict(_DEFAULT_CARDS, **{'debug-report.md': b'\xff\xfe\n'})
        debug_tree = self._make_packed_tree(debug_cards, label='non-utf8-debug')

        with self._use_tree(review_tree):
            self._assert_review_refusal('REVIEW_RULES_NOT_UTF8')
        with self._use_tree(debug_tree):
            self._assert_debug_refusal('HIGH_DEBUG_RULES_NOT_UTF8')

    def test_oversized_cards_refuse_with_too_large_code(self):
        os.environ[trust.PROJECT_ENV] = 'alpha'
        review_cards = dict(
            _DEFAULT_CARDS,
            **{'formal-verdict.md': b'x' * skill_manifest.MAX_REVIEW_PREFIX_SIZE},
        )
        review_tree = self._make_packed_tree(review_cards, label='oversized-review')
        debug_cards = dict(
            _DEFAULT_CARDS,
            **{'debug-report.md': b'x' * skill_manifest.MAX_DEBUG_PREFIX_SIZE},
        )
        debug_tree = self._make_packed_tree(debug_cards, label='oversized-debug')

        with self._use_tree(review_tree):
            self._assert_review_refusal('REVIEW_RULES_TOO_LARGE')
        with self._use_tree(debug_tree):
            self._assert_debug_refusal('HIGH_DEBUG_RULES_TOO_LARGE')

        ok_tree = self._make_packed_tree(label='packed-limit')
        too_large_err = LLMToolError(installed_package.PACKED_FILE_TOO_LARGE)
        too_large_err.completion_code = installed_package.PACKED_FILE_TOO_LARGE
        with self._use_tree(ok_tree), \
                patch.object(installed_package, 'read_packed_file',
                             side_effect=too_large_err):
            self._assert_review_refusal('REVIEW_RULES_TOO_LARGE')
            self._assert_debug_refusal('HIGH_DEBUG_RULES_TOO_LARGE')


if __name__ == '__main__':
    unittest.main()
