"""Tests for post-merge canonical checkout fast-forward in task_advance (#1019)."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import task_advance
from llmtool.ai_github_exec import AiIdentityError


HEAD = 'a' * 40
MAIN_SHA = 'e' * 40
CODE = task_advance.INSTALLED_CHECKOUT_FAST_FORWARD_FAILED


def _git(cwd, *args):
    return subprocess.run(
        ['git', *args], cwd=str(cwd), check=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout


class _FakeStore:
    def __init__(self, record):
        self.record = dict(record)

    def get(self, task_id):
        if task_id != self.record.get('task_id'):
            raise KeyError(task_id)
        return dict(self.record)

    def compare_and_update(self, task_id, expected=None, **fields):
        if task_id != self.record.get('task_id'):
            raise KeyError(task_id)
        self.record.update(fields)
        return dict(self.record)

    def update(self, task_id, **fields):
        if task_id != self.record.get('task_id'):
            raise KeyError(task_id)
        self.record.update(fields)
        return dict(self.record)


def _make_record():
    return {
        'task_id': '1' * 32,
        'run_id': '2' * 32,
        'record_sha256': 'r' * 64,
        'state': 'PM_RESPONDED',
        'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_REVIEW',
                       'evidence': {'result': {'result_head': HEAD}}},
        'review_dispatch_claim': [{
            'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
            'review_result': {'verdict': 'PASS'}}],
        'completion_events': [{
            'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
            'outcome': 'REVIEW_PASS'}],
        'review_repair_claims': [],
    }


def _github_get(path):
    if path == 'branches/main':
        return {'commit': {'sha': MAIN_SHA}}
    if path.startswith('compare/'):
        return {'status': 'ahead'}
    if path.startswith('commits/'):
        return {'total_count': 2, 'check_runs': [
            {'head_sha': HEAD, 'name': 'check (Linux 3.14)',
             'status': 'completed', 'conclusion': 'success'},
            {'head_sha': HEAD, 'name': 'check (macOS 3.13)',
             'status': 'completed', 'conclusion': 'success'},
        ]}
    if path.endswith('/files?per_page=100'):
        return [{'filename': 'tools/llmtool/llmtool/module.py'}]
    if path == 'pulls/17':
        return {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
                'mergeable': True, 'mergeable_state': 'clean', 'labels': [{'name': 'mac-ci'}]}
    return []


class TaskAdvanceAutoFastForwardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.bare = self.root / 'origin.git'
        self.canonical = self.root / 'canonical'
        self.pusher = self.root / 'pusher'

        _git(self.root, 'init', '--bare', str(self.bare))
        _git(self.root, 'init', '-b', 'main', str(self.canonical))
        _git(self.canonical, 'config', 'user.name', 'Test User')
        _git(self.canonical, 'config', 'user.email', 'test-user@example.invalid')
        _git(self.canonical, 'config', 'commit.gpgsign', 'false')
        (self.canonical / 'README.md').write_text('base\n', encoding='utf-8')
        _git(self.canonical, 'add', 'README.md')
        _git(self.canonical, 'commit', '-m', 'base')
        _git(self.canonical, 'remote', 'add', 'origin', str(self.bare))
        _git(self.canonical, 'push', '-u', 'origin', 'main')
        self.base_sha = _git(self.canonical, 'rev-parse', 'HEAD').strip()

        _git(self.root, 'clone', str(self.bare), str(self.pusher))
        _git(self.pusher, 'config', 'user.name', 'Test Pusher')
        _git(self.pusher, 'config', 'user.email', 'test-pusher@example.invalid')
        _git(self.pusher, 'config', 'commit.gpgsign', 'false')
        _git(self.pusher, 'checkout', 'main')
        (self.pusher / 'merged.txt').write_text('merged change\n', encoding='utf-8')
        _git(self.pusher, 'add', 'merged.txt')
        _git(self.pusher, 'commit', '-m', 'merged pr')
        _git(self.pusher, 'push', 'origin', 'main')
        self.merged_sha = _git(self.pusher, 'rev-parse', 'HEAD').strip()

    def _run_merge_advance(self, *, merge=True, pr_override=None):
        task = _make_record()
        store = _FakeStore(task)
        task_id = task['task_id']
        d6 = {'root': str(self.root / 'd6'), 'task_id': 'executor-1', 'result_head': HEAD,
              'recorded_result_head': HEAD, 'registered_result_head': HEAD, 'dirty': False}

        def gh_get(path):
            if path == 'pulls/17' and pr_override is not None:
                return pr_override
            return _github_get(path)

        def gh_runner(_root, args):
            return subprocess.CompletedProcess(['gh', *args], 0, b'', b'')

        with patch.object(task_advance, '_d6_snapshot', return_value=d6), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_installed_checkout_root', return_value=self.canonical), \
             patch.object(task_advance, 'verified_ai_env',
                          return_value=dict(os.environ, GIT_TERMINAL_PROMPT='0')):
            result = task_advance.advance(
                task_id=task_id, store=store, pr_number=17, merge=merge,
                github_get=gh_get, merge_gh_runner=gh_runner)
        return result, store.get(task_id)

    def test_merge_success_fast_forwards_canonical_checkout_to_main(self):
        result, stored = self._run_merge_advance()
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(result['next'], 'MERGED')
        self.assertEqual(result['codes'], [])
        self.assertEqual(stored['merge_attempt']['state'], 'MERGED')
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.merged_sha)
        self.assertEqual((self.canonical / 'merged.txt').read_text(encoding='utf-8'),
                         'merged change\n')

    def test_dirty_checkout_changes_nothing_and_keeps_merge_success(self):
        (self.canonical / 'README.md').write_text('local edit\n', encoding='utf-8')
        (self.canonical / 'untracked.txt').write_text('keep me\n', encoding='utf-8')

        result, stored = self._run_merge_advance()
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(result['next'], 'MERGED')
        self.assertEqual(result['codes'], [CODE])
        self.assertEqual(stored['merge_attempt']['state'], 'MERGED')
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)
        self.assertEqual((self.canonical / 'README.md').read_text(encoding='utf-8'),
                         'local edit\n')
        self.assertEqual((self.canonical / 'untracked.txt').read_text(encoding='utf-8'),
                         'keep me\n')
        self.assertFalse((self.canonical / 'merged.txt').exists())

    def test_wrong_branch_and_detached_head_change_nothing(self):
        _git(self.canonical, 'checkout', '-b', 'feature/local')
        result, stored = self._run_merge_advance()
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(result['codes'], [CODE])
        self.assertEqual(stored['merge_attempt']['state'], 'MERGED')
        self.assertEqual(_git(self.canonical, 'symbolic-ref', '--short', 'HEAD').strip(),
                         'feature/local')
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)
        self.assertEqual(_git(self.canonical, 'rev-parse', 'main').strip(), self.base_sha)

        _git(self.canonical, 'checkout', '--detach', self.base_sha)
        detached_result, detached_stored = self._run_merge_advance()
        self.assertEqual(detached_result['step'], 'MERGED')
        self.assertEqual(detached_result['codes'], [CODE])
        self.assertEqual(detached_stored['merge_attempt']['state'], 'MERGED')
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)

    def test_diverged_main_not_fast_forwardable_changes_nothing(self):
        (self.canonical / 'local_only.txt').write_text('diverged\n', encoding='utf-8')
        _git(self.canonical, 'add', 'local_only.txt')
        _git(self.canonical, 'commit', '-m', 'local diverged commit')
        diverged_sha = _git(self.canonical, 'rev-parse', 'HEAD').strip()

        result, stored = self._run_merge_advance()
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(result['codes'], [CODE])
        self.assertEqual(stored['merge_attempt']['state'], 'MERGED')
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), diverged_sha)
        self.assertFalse((self.canonical / 'merged.txt').exists())
        self.assertEqual(_git(self.canonical, 'status', '--porcelain'), '')

    def test_ahead_main_not_fast_forwardable_changes_nothing(self):
        _git(self.canonical, 'fetch', '--quiet', '--no-tags', 'origin', 'main')
        _git(self.canonical, 'merge', '--ff-only', 'FETCH_HEAD')
        (self.canonical / 'local_ahead.txt').write_text('ahead\n', encoding='utf-8')
        _git(self.canonical, 'add', 'local_ahead.txt')
        _git(self.canonical, 'commit', '-m', 'local ahead commit')
        ahead_sha = _git(self.canonical, 'rev-parse', 'HEAD').strip()

        result, stored = self._run_merge_advance()
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(result['codes'], [CODE])
        self.assertEqual(stored['merge_attempt']['state'], 'MERGED')
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), ahead_sha)
        self.assertEqual(_git(self.canonical, 'status', '--porcelain'), '')

    def test_hidden_untracked_files_config_changes_nothing(self):
        _git(self.canonical, 'config', 'status.showUntrackedFiles', 'no')
        (self.canonical / 'hidden_untracked.txt').write_text('keep me\n', encoding='utf-8')

        result, stored = self._run_merge_advance()
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(result['codes'], [CODE])
        self.assertEqual(stored['merge_attempt']['state'], 'MERGED')
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)
        self.assertEqual((self.canonical / 'hidden_untracked.txt').read_text(encoding='utf-8'),
                         'keep me\n')
        self.assertFalse((self.canonical / 'merged.txt').exists())

    def test_head_lock_blocks_concurrent_branch_switch_and_fails_closed_if_locked(self):
        head_lock = Path(_git(self.canonical, 'rev-parse', '--git-dir').strip())
        if not head_lock.is_absolute():
            head_lock = self.canonical / head_lock
        head_lock = head_lock / 'HEAD.lock'

        head_lock.write_text('held\n', encoding='utf-8')
        try:
            outcome_locked = {'step': 'MERGED', 'codes': []}
            task_advance._fast_forward_installed_checkout(
                outcome_locked, repo_root=self.canonical)
            self.assertEqual(outcome_locked['step'], 'MERGED')
            self.assertEqual(outcome_locked['codes'], [CODE])
            self.assertTrue(head_lock.exists())
            self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)
            self.assertFalse((self.canonical / 'merged.txt').exists())
        finally:
            head_lock.unlink(missing_ok=True)

        checkout_attempts = []

        def late_switch_on_merge_base(root, args):
            proc = subprocess.run(
                ['git', *args], cwd=root, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
            if args[:1] == ['merge-base'] and proc.returncode == 0:
                attempt = subprocess.run(
                    ['git', 'checkout', '-b', 'feature/late'], cwd=root,
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, text=True, check=False)
                checkout_attempts.append(attempt.returncode)
            return proc

        outcome_protected = {'step': 'MERGED', 'codes': []}
        task_advance._fast_forward_installed_checkout(
            outcome_protected, repo_root=self.canonical,
            git_runner=late_switch_on_merge_base)
        self.assertEqual(len(checkout_attempts), 1)
        self.assertNotEqual(checkout_attempts[0], 0)
        self.assertEqual(outcome_protected['step'], 'MERGED')
        self.assertEqual(outcome_protected['codes'], [])
        self.assertFalse(head_lock.exists())
        self.assertEqual(_git(self.canonical, 'symbolic-ref', '--quiet', 'HEAD').strip(),
                         'refs/heads/main')
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.merged_sha)
        self.assertEqual((self.canonical / 'merged.txt').read_text(encoding='utf-8'),
                         'merged change\n')

    def test_command_failure_reports_fixed_code_and_preserves_merge_state(self):
        def failing_runner(_root, _args):
            raise OSError('git unavailable')

        outcome = {'step': 'MERGED', 'codes': []}
        task_advance._fast_forward_installed_checkout(
            outcome, repo_root=self.canonical, git_runner=failing_runner)
        self.assertEqual(outcome['step'], 'MERGED')
        self.assertEqual(outcome['codes'], [CODE])
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)

        # AiIdentityError on fetch also fails closed without changing the merge result.
        with patch.object(task_advance, '_installed_checkout_root', return_value=self.canonical), \
             patch.object(task_advance, 'verified_ai_env',
                          side_effect=AiIdentityError('GITHUB_AI_IDENTITY_INVALID')):
            outcome_id = {'step': 'MERGED', 'codes': []}
            task_advance._fast_forward_installed_checkout(outcome_id)
        self.assertEqual(outcome_id['codes'], [CODE])
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)

        # Non-zero return code from git merge --ff-only reports the fixed code.
        def non_zero_merge(root, args):
            if args[:1] == ['merge']:
                return subprocess.CompletedProcess(['git', *args], 1, '', 'cannot ff')
            return subprocess.run(
                ['git', *args], cwd=root, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)

        outcome_rc = {'step': 'MERGED', 'codes': []}
        task_advance._fast_forward_installed_checkout(
            outcome_rc, repo_root=self.canonical, git_runner=non_zero_merge)
        self.assertEqual(outcome_rc['codes'], [CODE])
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)

    def test_interleaved_branch_switch_or_dirty_during_fetch_changes_nothing(self):
        def switch_branch_on_fetch(root, args):
            proc = subprocess.run(
                ['git', *args], cwd=root, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
            if args[:1] == ['fetch'] and proc.returncode == 0:
                _git(self.canonical, 'checkout', '-b', 'feature/interleaved')
            return proc

        outcome_branch = {'step': 'MERGED', 'codes': []}
        task_advance._fast_forward_installed_checkout(
            outcome_branch, repo_root=self.canonical, git_runner=switch_branch_on_fetch)
        self.assertEqual(outcome_branch['step'], 'MERGED')
        self.assertEqual(outcome_branch['codes'], [CODE])
        self.assertEqual(_git(self.canonical, 'symbolic-ref', '--short', 'HEAD').strip(),
                         'feature/interleaved')
        self.assertEqual(_git(self.canonical, 'rev-parse', 'feature/interleaved').strip(),
                         self.base_sha)
        self.assertEqual(_git(self.canonical, 'rev-parse', 'main').strip(), self.base_sha)
        self.assertFalse((self.canonical / 'merged.txt').exists())

        _git(self.canonical, 'checkout', 'main')

        def dirty_file_on_fetch(root, args):
            proc = subprocess.run(
                ['git', *args], cwd=root, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
            if args[:1] == ['fetch'] and proc.returncode == 0:
                (self.canonical / 'README.md').write_text('concurrent edit\n', encoding='utf-8')
            return proc

        outcome_dirty = {'step': 'MERGED', 'codes': []}
        task_advance._fast_forward_installed_checkout(
            outcome_dirty, repo_root=self.canonical, git_runner=dirty_file_on_fetch)
        self.assertEqual(outcome_dirty['step'], 'MERGED')
        self.assertEqual(outcome_dirty['codes'], [CODE])
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)
        self.assertEqual((self.canonical / 'README.md').read_text(encoding='utf-8'),
                         'concurrent edit\n')
        self.assertFalse((self.canonical / 'merged.txt').exists())

    def test_refused_merge_does_not_fast_forward_checkout(self):
        refused_pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
                      'mergeable': False, 'mergeable_state': 'dirty',
                      'labels': [{'name': 'mac-ci'}]}
        result, stored = self._run_merge_advance(pr_override=refused_pr)
        self.assertEqual(result['step'], 'MERGE_REFUSED')
        self.assertNotIn(CODE, result['codes'])
        self.assertNotIn('merge_attempt', stored)
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)

    def test_stored_merged_replay_fast_forwards_checkout_after_condition_cleared(self):
        task = _make_record()
        store = _FakeStore(task)
        task_id = task['task_id']
        d6 = {'root': str(self.root / 'd6'), 'task_id': 'executor-1', 'result_head': HEAD,
              'recorded_result_head': HEAD, 'registered_result_head': HEAD, 'dirty': False}
        merged_pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'closed', 'merged': True,
                     'mergeable': None, 'labels': [{'name': 'mac-ci'}]}
        gh_calls = []

        def gh_runner(_root, args):
            gh_calls.append(list(args))
            return subprocess.CompletedProcess(['gh', *args], 0, b'', b'')

        _git(self.canonical, 'checkout', '-b', 'feature/local')
        with patch.object(task_advance, '_d6_snapshot', return_value=d6), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_installed_checkout_root', return_value=self.canonical), \
             patch.object(task_advance, 'verified_ai_env',
                          return_value=dict(os.environ, GIT_TERMINAL_PROMPT='0')):
            first = task_advance.advance(
                task_id=task_id, store=store, pr_number=17, merge=True,
                github_get=_github_get, merge_gh_runner=gh_runner)
            self.assertEqual(first['step'], 'MERGED')
            self.assertEqual(first['codes'], [CODE])
            self.assertEqual(store.get(task_id)['merge_attempt']['state'], 'MERGED')
            self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)

            # Still dirty on main: replay stays MERGED with the fixed code and changes nothing.
            _git(self.canonical, 'checkout', 'main')
            (self.canonical / 'README.md').write_text('local edit\n', encoding='utf-8')
            still_dirty = task_advance.advance(
                task_id=task_id, store=store, pr_number=17, merge=True,
                github_get=lambda path: merged_pr if path == 'pulls/17' else _github_get(path),
                merge_gh_runner=gh_runner)
            self.assertEqual(still_dirty['step'], 'MERGED')
            self.assertEqual(still_dirty['codes'], [CODE])
            self.assertTrue(still_dirty['result']['replay'])
            self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)

            # Once clean on main, replay fast-forwards the canonical checkout without re-merging.
            (self.canonical / 'README.md').write_text('base\n', encoding='utf-8')
            recovered = task_advance.advance(
                task_id=task_id, store=store, pr_number=17, merge=True,
                github_get=lambda path: merged_pr if path == 'pulls/17' else _github_get(path),
                merge_gh_runner=gh_runner)

        self.assertEqual(recovered['step'], 'MERGED')
        self.assertEqual(recovered['next'], 'MERGED')
        self.assertEqual(recovered['codes'], [])
        self.assertTrue(recovered['result']['replay'])
        self.assertEqual(store.get(task_id)['merge_attempt']['state'], 'MERGED')
        self.assertEqual(sum(1 for args in gh_calls if args[:2] == ['pr', 'merge']), 1)
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.merged_sha)
        self.assertEqual((self.canonical / 'merged.txt').read_text(encoding='utf-8'),
                         'merged change\n')

    def test_ignored_file_collision_preserves_local_file_and_reports_fixed_code(self):
        exclude = self.canonical / '.git' / 'info' / 'exclude'
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text('/merged.txt\n', encoding='utf-8')
        (self.canonical / 'merged.txt').write_text('local content\n', encoding='utf-8')
        self.assertEqual(_git(self.canonical, 'check-ignore', 'merged.txt').strip(), 'merged.txt')
        self.assertEqual(_git(self.canonical, 'status', '--porcelain', '--untracked-files=all'), '')

        result, stored = self._run_merge_advance()
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(result['next'], 'MERGED')
        self.assertEqual(result['codes'], [CODE])
        self.assertEqual(stored['merge_attempt']['state'], 'MERGED')
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)
        self.assertEqual(_git(self.canonical, 'symbolic-ref', '--short', 'HEAD').strip(), 'main')
        self.assertEqual(_git(self.canonical, 'ls-files', 'merged.txt'), '')
        self.assertEqual((self.canonical / 'merged.txt').read_text(encoding='utf-8'),
                         'local content\n')

    def test_unrelated_ignored_file_does_not_block_fast_forward(self):
        exclude = self.canonical / '.git' / 'info' / 'exclude'
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text('/local_ignored.txt\n', encoding='utf-8')
        (self.canonical / 'local_ignored.txt').write_text('keep ignored\n', encoding='utf-8')

        result, stored = self._run_merge_advance()
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(result['next'], 'MERGED')
        self.assertEqual(result['codes'], [])
        self.assertEqual(stored['merge_attempt']['state'], 'MERGED')
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.merged_sha)
        self.assertEqual((self.canonical / 'merged.txt').read_text(encoding='utf-8'),
                         'merged change\n')
        self.assertEqual((self.canonical / 'local_ignored.txt').read_text(encoding='utf-8'),
                         'keep ignored\n')

    def test_stored_merged_replay_preserves_ignored_collision_then_recovers(self):
        exclude = self.canonical / '.git' / 'info' / 'exclude'
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text('/merged.txt\n', encoding='utf-8')
        (self.canonical / 'merged.txt').write_text('local content\n', encoding='utf-8')

        task = _make_record()
        store = _FakeStore(task)
        task_id = task['task_id']
        d6 = {'root': str(self.root / 'd6'), 'task_id': 'executor-1', 'result_head': HEAD,
              'recorded_result_head': HEAD, 'registered_result_head': HEAD, 'dirty': False}
        merged_pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'closed', 'merged': True,
                     'mergeable': None, 'labels': [{'name': 'mac-ci'}]}
        gh_calls = []

        def gh_runner(_root, args):
            gh_calls.append(list(args))
            return subprocess.CompletedProcess(['gh', *args], 0, b'', b'')

        with patch.object(task_advance, '_d6_snapshot', return_value=d6), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_installed_checkout_root', return_value=self.canonical), \
             patch.object(task_advance, 'verified_ai_env',
                          return_value=dict(os.environ, GIT_TERMINAL_PROMPT='0')):
            first = task_advance.advance(
                task_id=task_id, store=store, pr_number=17, merge=True,
                github_get=_github_get, merge_gh_runner=gh_runner)
            self.assertEqual(first['step'], 'MERGED')
            self.assertEqual(first['codes'], [CODE])
            self.assertEqual(store.get(task_id)['merge_attempt']['state'], 'MERGED')
            self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)
            self.assertEqual(_git(self.canonical, 'ls-files', 'merged.txt'), '')
            self.assertEqual((self.canonical / 'merged.txt').read_text(encoding='utf-8'),
                             'local content\n')

            still_blocked = task_advance.advance(
                task_id=task_id, store=store, pr_number=17, merge=True,
                github_get=lambda path: merged_pr if path == 'pulls/17' else _github_get(path),
                merge_gh_runner=gh_runner)
            self.assertEqual(still_blocked['step'], 'MERGED')
            self.assertEqual(still_blocked['codes'], [CODE])
            self.assertTrue(still_blocked['result']['replay'])
            self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.base_sha)
            self.assertEqual((self.canonical / 'merged.txt').read_text(encoding='utf-8'),
                             'local content\n')

            (self.canonical / 'merged.txt').unlink()
            recovered = task_advance.advance(
                task_id=task_id, store=store, pr_number=17, merge=True,
                github_get=lambda path: merged_pr if path == 'pulls/17' else _github_get(path),
                merge_gh_runner=gh_runner)

        self.assertEqual(recovered['step'], 'MERGED')
        self.assertEqual(recovered['next'], 'MERGED')
        self.assertEqual(recovered['codes'], [])
        self.assertTrue(recovered['result']['replay'])
        self.assertEqual(store.get(task_id)['merge_attempt']['state'], 'MERGED')
        self.assertEqual(sum(1 for args in gh_calls if args[:2] == ['pr', 'merge']), 1)
        self.assertEqual(_git(self.canonical, 'rev-parse', 'HEAD').strip(), self.merged_sha)
        self.assertEqual((self.canonical / 'merged.txt').read_text(encoding='utf-8'),
                         'merged change\n')


if __name__ == '__main__':
    unittest.main()
