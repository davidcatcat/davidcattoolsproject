"""#1019: task advance fast-forwards the installed (canonical) checkout after a merge.

The fast-forward tests run real git against throwaway repositories built in a
temporary directory (a bare "origin" on the local disk, a seed clone that
publishes commits, and the canonical clone under test). No network is used.
The wiring tests patch the fast-forward itself and drive `advance`.
"""

import contextlib
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from llmtool import task_advance

CODE = 'INSTALLED_CHECKOUT_FAST_FORWARD_FAILED'


class _Repos:
    """origin (bare), seed (publisher) and canon (the checkout under test)."""

    def __init__(self, base):
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0',
                        GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                        GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')
        self.origin = os.path.join(base, 'origin.git')
        self.seed = os.path.join(base, 'seed')
        self.canon = os.path.join(base, 'canon')
        self.git(base, 'init', '-q', '--bare', '-b', 'main', self.origin)
        self.git(base, 'init', '-q', '-b', 'main', self.seed)
        self.write(self.seed, '.gitignore', 'ignored.txt\nnew.txt\n')
        self.write(self.seed, 'a.txt', 'a0\n')
        self.write(self.seed, 'b.txt', 'b0\n')
        self.git(self.seed, 'add', '.')
        self.git(self.seed, 'commit', '-q', '-m', 'c0')
        self.c0 = self.rev(self.seed)
        self.git(self.seed, 'remote', 'add', 'origin', self.origin)
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.write(self.seed, 'b.txt', 'b1\n')
        self.git(self.seed, 'commit', '-q', '-am', 'c1')
        self.c1 = self.rev(self.seed)
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        self.git(base, 'clone', '-q', self.origin, self.canon)
        self.c2 = None

    def git(self, cwd, *args):
        result = subprocess.run(['git', *args], cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=self.env, check=False, timeout=60)
        if result.returncode != 0:
            raise AssertionError(f'git {args} failed: {result.stderr.decode()}')
        return result.stdout.decode().strip()

    def run(self, root, args):
        """The runner the code under test receives: real git, no guard."""
        return subprocess.run(['git', *args], cwd=root, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=self.env, check=False, timeout=60)

    @staticmethod
    def write(root, name, text):
        with open(os.path.join(root, name), 'w', encoding='utf-8') as handle:
            handle.write(text)

    @staticmethod
    def read(root, name):
        with open(os.path.join(root, name), encoding='utf-8') as handle:
            return handle.read()

    def rev(self, root, ref='HEAD'):
        return self.git(root, 'rev-parse', '--verify', ref)

    def publish_c2(self):
        """Origin main moves one commit ahead: a.txt changes, new.txt and fresh.txt are added."""
        self.write(self.seed, 'a.txt', 'a2\n')
        self.write(self.seed, 'new.txt', 'n2\n')
        self.write(self.seed, 'fresh.txt', 'f2\n')
        self.git(self.seed, 'add', '-f', 'a.txt', 'new.txt', 'fresh.txt')
        self.git(self.seed, 'commit', '-q', '-m', 'c2')
        self.c2 = self.rev(self.seed)
        self.git(self.seed, 'push', '-q', 'origin', 'main')
        return self.c2

    def heads(self):
        out = self.git(self.canon, 'for-each-ref', '--format=%(refname)=%(objectname)',
                       'refs/heads')
        return dict(line.split('=') for line in out.splitlines())

    def head_ref(self):
        result = self.run(self.canon, ['symbolic-ref', '-q', 'HEAD'])
        return result.stdout.decode().strip() if result.returncode == 0 else None

    def status(self):
        return self.git(self.canon, 'status', '--porcelain')

    def fast_forward(self, runner=None):
        return task_advance._fast_forward_installed_checkout(self.canon, runner or self.run)

    def switching_runner(self, point, branch):
        """A runner that switches the checkout to branch right before the first `point` command."""
        seen = []

        def run(root, args):
            if args and args[0] == point and not seen:
                seen.append(self.run(root, ['checkout', '-q', branch]).returncode)
            return self.run(root, args)
        return run, seen


class _Base(unittest.TestCase):
    def repos(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return _Repos(os.path.realpath(tmp.name))


class FastForwardRealGitTests(_Base):
    def test_main_moves_only_from_the_verified_sha_to_the_fetched_sha(self):
        repos = self.repos()
        repos.git(repos.canon, 'branch', 'feature', repos.c0)
        target = repos.publish_c2()
        before = repos.heads()
        self.assertEqual(before['refs/heads/main'], repos.c1)
        self.assertIsNone(repos.fast_forward())
        after = repos.heads()
        self.assertEqual(after['refs/heads/main'], target)
        self.assertEqual({k: v for k, v in after.items() if k != 'refs/heads/main'},
                         {k: v for k, v in before.items() if k != 'refs/heads/main'})
        self.assertEqual(repos.head_ref(), 'refs/heads/main')
        self.assertEqual(repos.read(repos.canon, 'a.txt'), 'a2\n')
        self.assertEqual(repos.read(repos.canon, 'new.txt'), 'n2\n')
        self.assertEqual(repos.status(), '')

    def test_already_up_to_date_changes_nothing(self):
        repos = self.repos()
        before = repos.heads()
        self.assertIsNone(repos.fast_forward())
        self.assertEqual(repos.heads(), before)
        self.assertEqual(repos.status(), '')

    def test_a_modified_tracked_file_refuses(self):
        repos = self.repos()
        repos.publish_c2()
        repos.write(repos.canon, 'a.txt', 'local edit\n')
        before = repos.heads()
        self.assertEqual(repos.fast_forward(), 'DIRTY')
        self.assertEqual(repos.heads(), before)
        self.assertEqual(repos.read(repos.canon, 'a.txt'), 'local edit\n')

    def test_an_untracked_file_in_the_way_is_never_overwritten(self):
        repos = self.repos()
        repos.publish_c2()
        repos.write(repos.canon, 'fresh.txt', 'local untracked\n')
        before = repos.heads()
        self.assertEqual(repos.fast_forward(), 'DIRTY')
        self.assertEqual(repos.heads(), before)
        self.assertEqual(repos.read(repos.canon, 'fresh.txt'), 'local untracked\n')

    def test_an_ignored_file_in_the_way_is_never_overwritten(self):
        repos = self.repos()
        repos.publish_c2()
        repos.write(repos.canon, 'new.txt', 'local ignored\n')
        self.assertEqual(repos.status(), '')  # ignored: git status does not show it
        before = repos.heads()
        self.assertEqual(repos.fast_forward(), 'WOULD_OVERWRITE')
        self.assertEqual(repos.heads(), before)
        self.assertEqual(repos.read(repos.canon, 'new.txt'), 'local ignored\n')
        self.assertEqual(repos.read(repos.canon, 'a.txt'), 'a0\n')

    def test_an_ignored_file_where_a_new_directory_goes_is_never_overwritten(self):
        repos = self.repos()
        os.makedirs(os.path.join(repos.seed, 'docs'))
        repos.write(repos.seed, os.path.join('docs', 'page.txt'), 'p\n')
        repos.git(repos.seed, 'add', '-f', 'docs/page.txt')
        repos.git(repos.seed, 'commit', '-q', '-m', 'adds docs/page.txt')
        repos.git(repos.seed, 'push', '-q', 'origin', 'main')
        repos.write(repos.canon, 'docs', 'a local file named like the directory\n')
        # Not ignored, so git status shows it; either way it must survive.
        before = repos.heads()
        self.assertIsNotNone(repos.fast_forward())
        self.assertEqual(repos.heads(), before)
        self.assertEqual(repos.read(repos.canon, 'docs'),
                         'a local file named like the directory\n')

    def test_head_not_on_main_refuses(self):
        for name in ('branch', 'detached'):
            with self.subTest(name):
                repos = self.repos()
                repos.publish_c2()
                repos.git(repos.canon, 'branch', 'feature', repos.c1)
                repos.git(repos.canon, 'checkout', '-q',
                          'feature' if name == 'branch' else '--detach')
                before = repos.heads()
                self.assertEqual(repos.fast_forward(), 'NOT_ON_MAIN')
                self.assertEqual(repos.heads(), before)

    def test_a_local_main_that_is_not_an_ancestor_refuses(self):
        repos = self.repos()
        repos.publish_c2()
        repos.write(repos.canon, 'b.txt', 'b local commit\n')
        repos.git(repos.canon, 'commit', '-q', '-am', 'local only')
        before = repos.heads()
        self.assertEqual(repos.fast_forward(), 'NOT_FAST_FORWARD')
        self.assertEqual(repos.heads(), before)

    def test_a_failed_fetch_refuses(self):
        repos = self.repos()
        repos.publish_c2()
        repos.git(repos.canon, 'remote', 'set-url', 'origin',
                  os.path.join(os.path.dirname(repos.origin), 'missing.git'))
        before = repos.heads()
        self.assertEqual(repos.fast_forward(), 'FETCH_FAILED')
        self.assertEqual(repos.heads(), before)

    def test_a_runner_that_raises_or_is_guard_refused_never_raises(self):
        repos = self.repos()
        repos.publish_c2()

        def failing(_root, _args):
            raise OSError('no git')

        def guard_refused(_root, _args):
            raise task_advance._ExternalActionRefused('TASK_LINEAGE_ENDED')
        for runner in (failing, guard_refused, lambda *_a: None):
            with self.subTest(runner):
                self.assertIsNotNone(repos.fast_forward(runner))
        self.assertEqual(repos.heads()['refs/heads/main'], repos.c1)

    def test_a_bad_root_refuses(self):
        for root in (None, '', 'relative/path', '/nonexistent-autoff-root'):
            with self.subTest(root=root):
                self.assertEqual(
                    task_advance._fast_forward_installed_checkout(root, lambda *_a: None),
                    'ROOT_INVALID')


class FastForwardBranchSwitchTests(_Base):
    """A concurrent switch must never make a branch other than main move (review #3173 v1 F1)."""

    def test_switch_just_before_the_working_tree_update(self):
        for where in ('same as main', 'older than main'):
            with self.subTest(where):
                repos = self.repos()
                repos.git(repos.canon, 'branch', 'feature',
                          repos.c1 if where == 'same as main' else repos.c0)
                target = repos.publish_c2()
                before = repos.heads()
                runner, seen = repos.switching_runner('read-tree', 'feature')
                reason = repos.fast_forward(runner)
                self.assertEqual(seen, [0], 'the test must really switch HEAD')
                self.assertIsNotNone(reason)
                if where == 'same as main':
                    self.assertEqual(reason, 'NOT_ON_MAIN')
                self.assertEqual(repos.head_ref(), 'refs/heads/feature')
                self.assertEqual(repos.heads(), before)
                self.assertNotEqual(repos.heads()['refs/heads/main'], target)

    def test_switch_just_before_the_ref_update(self):
        repos = self.repos()
        repos.git(repos.canon, 'branch', 'feature', repos.c1)
        target = repos.publish_c2()
        before = repos.heads()
        runner, seen = repos.switching_runner('update-ref', 'feature')
        reason = repos.fast_forward(runner)
        self.assertEqual(seen, [0], 'the test must really switch HEAD')
        self.assertEqual(reason, 'HEAD_OR_MAIN_CHANGED')
        self.assertEqual(repos.head_ref(), 'refs/heads/feature')
        after = repos.heads()
        self.assertEqual(after['refs/heads/feature'], before['refs/heads/feature'])
        # The only ref that may ever change is main, and it was put back.
        self.assertEqual(after, before)
        self.assertNotEqual(after['refs/heads/main'], target)

    def test_a_main_that_moved_since_the_check_is_not_overwritten(self):
        repos = self.repos()
        repos.git(repos.canon, 'branch', 'feature', repos.c1)
        repos.publish_c2()
        seen = []

        def runner(root, args):
            if args and args[0] == 'update-ref' and not seen:
                seen.append(repos.run(root, ['update-ref', 'refs/heads/main', repos.c0]))
            return repos.run(root, args)
        before = repos.heads()
        self.assertEqual(repos.fast_forward(runner), 'MAIN_MOVED')
        after = repos.heads()
        # Main is where the other process put it; nothing else changed.
        self.assertEqual(after['refs/heads/main'], repos.c0)
        self.assertEqual(after['refs/heads/feature'], before['refs/heads/feature'])
        self.assertEqual(repos.head_ref(), 'refs/heads/main')

    def test_after_merge_wiring_reports_the_failure_and_keeps_the_result(self):
        repos = self.repos()
        repos.git(repos.canon, 'branch', 'feature', repos.c1)
        repos.publish_c2()
        runner, seen = repos.switching_runner('read-tree', 'feature')
        before = repos.heads()
        result = {'step': 'MERGED', 'codes': [], 'result': {'pr': 17}}
        d6 = {'common_dir': os.path.join(repos.canon, '.git')}
        task_advance._fast_forward_after_merge(result, d6, runner)
        self.assertEqual(seen, [0])
        self.assertEqual(result, {'step': 'MERGED', 'codes': [CODE], 'result': {'pr': 17}})
        self.assertEqual(repos.heads(), before)

    def test_after_merge_wiring_success_adds_no_code(self):
        repos = self.repos()
        target = repos.publish_c2()
        result = {'step': 'MERGED', 'codes': [], 'result': {'pr': 17}}
        d6 = {'common_dir': os.path.join(repos.canon, '.git')}
        task_advance._fast_forward_after_merge(result, d6, repos.run)
        self.assertEqual(result, {'step': 'MERGED', 'codes': [], 'result': {'pr': 17}})
        self.assertEqual(repos.heads()['refs/heads/main'], target)

    def test_after_merge_wiring_without_a_usable_common_dir_reports_the_failure(self):
        for d6 in (None, {}, {'common_dir': None}, {'common_dir': 'rel/.git'},
                   {'common_dir': '/somewhere/not-git-dir'}):
            with self.subTest(d6=d6):
                result = {'step': 'MERGED', 'codes': []}
                task_advance._fast_forward_after_merge(result, d6, lambda *_a: None)
                self.assertEqual(result, {'step': 'MERGED', 'codes': [CODE]})


HEAD = 'a' * 40


class AdvanceWiringTests(unittest.TestCase):
    """advance calls the fast-forward after a merge and after a stored-merge replay."""

    def record(self, **changes):
        record = {
            'task_id': '1' * 32, 'run_id': '2' * 32, 'record_sha256': 'r' * 64,
            'developer': {'state': 'DEVELOPER_RESPONDED'},
            'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_REVIEW',
                           'evidence': {'result': {'result_head': HEAD}}},
            'review_dispatch_claim': [], 'review_repair_claims': [], 'completion_events': []}
        record.update(changes)
        return record

    def drive(self, record, *, merged_pr, fast_forward, merge_once=None):
        pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
              'mergeable': True}
        if merged_pr:
            pr.update(state='closed', merged=True, mergeable=None)
        d6 = {'root': '/repo/task', 'common_dir': '/canonical/.git', 'task_id': 'executor-1',
              'branch': 'task-branch', 'result_head': HEAD, 'recorded_result_head': HEAD,
              'registered_result_head': HEAD, 'dirty': False, 'state': 'CLEAN'}
        store = type('Store', (), {'get': lambda self, _id: dict(record)})()

        def github_get(path):
            return pr if path == 'pulls/17' else []
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(task_advance, '_d6_snapshot', return_value=d6))
            stack.enter_context(patch.object(task_advance, '_review_outcomes', return_value=[]))
            fast = stack.enter_context(patch.object(
                task_advance, '_fast_forward_installed_checkout', return_value=fast_forward))
            if merge_once is not None:
                stack.enter_context(patch.object(task_advance, '_merge_once',
                                                 return_value=merge_once))
            result = task_advance.advance(
                task_id=record['task_id'], store=store, pr_number=17, merge=True,
                github_get=github_get,
                merge_gh_runner=lambda *_a: None, publish_git_runner=lambda *_a: None)
        return result, fast

    def test_a_merge_just_made_fast_forwards_the_canonical_checkout(self):
        merged = {'step': 'MERGED', 'codes': [], 'result': {'pr': 17, 'head': HEAD}}
        result, fast = self.drive(self.record(), merged_pr=False, fast_forward=None,
                                  merge_once=dict(merged))
        fast.assert_called_once()
        self.assertEqual(fast.call_args.args[0], '/canonical')
        self.assertTrue(callable(fast.call_args.args[1]))
        self.assertEqual((result['step'], result['codes']), ('MERGED', []))

    def test_a_failed_fast_forward_only_adds_its_code(self):
        merged = {'step': 'MERGED', 'codes': [], 'result': {'pr': 17, 'head': HEAD}}
        result, fast = self.drive(self.record(), merged_pr=False, fast_forward='DIRTY',
                                  merge_once=dict(merged))
        fast.assert_called_once()
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(result['next'], 'MERGED')
        self.assertEqual(result['codes'], [CODE])
        self.assertEqual(result['result'], {'pr': 17, 'head': HEAD})

    def test_a_stored_merge_replay_also_fast_forwards(self):
        attempt = {'pr': 17, 'head_sha': HEAD, 'state': 'MERGED',
                   'claimed_at': '2026-11-13T00:00:00.000000Z'}
        for reason, codes in ((None, []), ('NOT_ON_MAIN', [CODE])):
            with self.subTest(reason):
                result, fast = self.drive(self.record(merge_attempt=attempt),
                                          merged_pr=True, fast_forward=reason)
                fast.assert_called_once()
                self.assertEqual(fast.call_args.args[0], '/canonical')
                self.assertEqual(result['step'], 'MERGED')
                self.assertTrue(result['result']['replay'])
                self.assertEqual(result['codes'], codes)

    def test_a_refused_merge_does_not_fast_forward(self):
        refused = {'step': 'MERGE_REFUSED', 'codes': ['MERGE_REVIEW_NOT_PASS'], 'result': None}
        result, fast = self.drive(self.record(), merged_pr=False, fast_forward=None,
                                  merge_once=refused)
        fast.assert_not_called()
        self.assertEqual(result['step'], 'MERGE_REFUSED')
        self.assertEqual(result['codes'], ['MERGE_REVIEW_NOT_PASS'])


if __name__ == '__main__':
    unittest.main()
