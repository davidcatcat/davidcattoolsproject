"""#1019: task advance fast-forwards the installed (canonical) checkout after a merge.

The fast-forward tests run real git against throwaway repositories built in a
temporary directory (a bare "origin" on the local disk, a seed clone that
publishes commits, and the canonical clone under test). No network is used.
The wiring tests patch the fast-forward itself and drive `advance`.
"""

import contextlib
import fcntl
import os
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from llmtool import task_advance

CODE = 'INSTALLED_CHECKOUT_FAST_FORWARD_FAILED'
REASON_KEY = 'installed_checkout_fast_forward_reason'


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
        self.assertEqual(result, {'step': 'MERGED', 'codes': [CODE], 'result': {'pr': 17},
                                  REASON_KEY: 'NOT_ON_MAIN'})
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
                self.assertEqual(result, {'step': 'MERGED', 'codes': [CODE],
                                          REASON_KEY: 'ROOT_INVALID'})


class FastForwardOverlapTests(_Base):
    """Two advances fast-forward one checkout at once, for two merges on origin's main.

    Writer A runs through the injected runner. Right before A's command number
    `at`, writer B runs a whole fast-forward of the same checkout (B overtakes
    A there). `at` walks every command A makes, so every step where B can
    overtake A is covered, in a fixed order.
    """

    FIRST = {'a.txt': 'a-m1\n', 'one.txt': 'o1\n'}
    VARIANTS = (
        ('second merge changes the same file', False, {'a.txt': 'a-m2\n', 'two.txt': 't2\n'}),
        ('second merge changes other files', False, {'b.txt': 'b-m2\n', 'two.txt': 't2\n'}),
        ('both merges on origin before A starts', True, {'a.txt': 'a-m2\n', 'two.txt': 't2\n'}),
    )

    @staticmethod
    def merge(repos, name, files):
        for path, text in files.items():
            repos.write(repos.seed, path, text)
        repos.git(repos.seed, 'add', *files)
        repos.git(repos.seed, 'commit', '-q', '-m', name)
        repos.git(repos.seed, 'push', '-q', 'origin', 'main')
        return repos.rev(repos.seed)

    def overtaking_runner(self, repos, at, second, outcome):
        count = [0]

        def run(root, args):
            if count[0] == at and 'b' not in outcome:
                outcome['tree_mid_update'] = repos.status() != ''
                if 'm2' not in outcome:
                    outcome['m2'] = self.merge(repos, 'm2', second)
                outcome['b'] = repos.fast_forward()
            count[0] += 1
            return repos.run(root, args)
        return run

    def drive(self, early, second, at):
        repos = self.repos()
        self.merge(repos, 'm1', self.FIRST)
        outcome = {}
        if early:
            outcome['m2'] = self.merge(repos, 'm2', second)
        outcome['a'] = repos.fast_forward(self.overtaking_runner(repos, at, second, outcome))
        return repos, outcome

    def assert_at_origin_main(self, repos, m2, second, label):
        self.assertEqual(repos.heads()['refs/heads/main'], m2, label)
        self.assertEqual(repos.head_ref(), 'refs/heads/main', label)
        self.assertEqual(repos.status(), '', label)
        expected = dict({'b.txt': 'b1\n'}, **self.FIRST)
        expected.update(second)
        for path, text in expected.items():
            self.assertEqual(repos.read(repos.canon, path), text, f'{label}: {path}')
        folder = task_advance._ff_progress_dir(repos.canon)
        self.assertEqual(os.listdir(folder) if os.path.isdir(folder) else [], [],
                         f'{label}: no in-progress record is left behind')

    def test_both_overlapping_fast_forwards_succeed_at_every_overtaking_step(self):
        for name, early, second in self.VARIANTS:
            with self.subTest(name):
                at = 0
                mid_update_seen = False
                while True:
                    repos, outcome = self.drive(early, second, at)
                    if 'b' not in outcome:
                        break  # A made fewer than `at` commands: every step was covered
                    label = f'{name}, B overtakes before command {at}'
                    self.assertIsNone(outcome['a'], label)
                    self.assertIsNone(outcome['b'], label)
                    self.assert_at_origin_main(repos, outcome['m2'], second, label)
                    mid_update_seen = mid_update_seen or outcome['tree_mid_update']
                    at += 1
                self.assertGreater(at, 10, 'A must have run its whole fast-forward')
                self.assertTrue(mid_update_seen,
                                'B must also overtake A between its tree update and its ref update')

    def test_after_merge_wiring_adds_no_code_when_another_writer_wins(self):
        repos = self.repos()
        self.merge(repos, 'm1', self.FIRST)
        second = {'b.txt': 'b-m2\n', 'two.txt': 't2\n'}
        outcome = {}

        def runner(root, args):
            if args and args[0] == 'update-ref' and 'b' not in outcome:
                outcome['m2'] = self.merge(repos, 'm2', second)
                outcome['b'] = repos.fast_forward()
            return repos.run(root, args)
        result = {'step': 'MERGED', 'codes': [], 'result': {'pr': 17}}
        d6 = {'common_dir': os.path.join(repos.canon, '.git')}
        task_advance._fast_forward_after_merge(result, d6, runner)
        self.assertIsNone(outcome['b'])
        self.assertEqual(result, {'step': 'MERGED', 'codes': [], 'result': {'pr': 17}})
        self.assert_at_origin_main(repos, outcome['m2'], second, 'wiring')

    def test_staged_changes_equal_to_origin_main_still_refuse_dirty(self):
        """Review #3768 v1 F1: a staged tree is never taken for another writer's update."""
        for variant in ('no record', 'a record that starts from another commit'):
            with self.subTest(variant):
                repos = self.repos()
                target = repos.publish_c2()
                repos.git(repos.canon, 'fetch', '-q', 'origin')
                # The user stages exactly the tree of origin's main; nothing else moves.
                repos.git(repos.canon, 'read-tree', '-m', '-u', repos.c1, target)
                if variant != 'no record':
                    folder = task_advance._ff_progress_dir(repos.canon)
                    os.makedirs(folder)
                    repos.write(folder, 'other', f'{repos.c0} {target}\n')
                staged = repos.status()
                self.assertNotEqual(staged, '')
                before = repos.heads()
                runner, calls = FastForwardAttemptsEndTests.counting(repos)
                result = {'step': 'MERGED', 'codes': []}
                task_advance._fast_forward_after_merge(
                    result, {'common_dir': os.path.join(repos.canon, '.git')}, runner)
                self.assertEqual(result, {'step': 'MERGED', 'codes': [CODE],
                                          REASON_KEY: 'DIRTY'})
                self.assertEqual(len(calls), 1)
                self.assertEqual(repos.heads(), before)
                self.assertEqual(repos.heads()['refs/heads/main'], repos.c1)
                self.assertEqual(repos.status(), staged)

    def test_main_already_holding_the_merge_at_a_refusal_is_success(self):
        repos = self.repos()
        repos.write(repos.canon, 'a.txt', 'local edit\n')
        before = repos.heads()
        self.assertIsNone(repos.fast_forward())
        self.assertEqual(repos.heads(), before)
        self.assertEqual(repos.read(repos.canon, 'a.txt'), 'local edit\n')

    @staticmethod
    def restat(repos, name, checked):
        """Give a tracked file a modification time in another second than the index holds.

        checked is the file's os.stat from before it was rewritten, which is
        what the index recorded. Rewriting a file, even with its own content,
        changes its stat data; whether git sees that depends on the clock
        second and on the git build. Moving mtime 7 s from the checked value
        makes the change certain, so a test never depends on timing.
        """
        path = os.path.join(repos.canon, name)
        os.utime(path, ns=(checked.st_atime_ns, checked.st_mtime_ns - 7 * 10 ** 9))

    def test_a_tracked_file_touched_after_the_check_refuses_the_tree_update(self):
        """Issue #3834 cause: a stat change after the check fails closed, content unchanged.

        read-tree -m -u refuses an index entry whose file stat no longer
        matches, without comparing content. With nothing else moving, the
        refusal stands. The #3768 overlap test once rewrote a.txt this way
        inside writer A's own runner and so failed when the clock crossed a
        second; a real second writer never does, it waits on the writer lock.
        """
        repos = self.repos()
        repos.publish_c2()
        touched = []

        def runner(root, args):
            if args and args[0] == 'read-tree' and not touched:
                checked = os.stat(os.path.join(repos.canon, 'a.txt'))
                original = repos.read(repos.canon, 'a.txt')
                repos.write(repos.canon, 'a.txt', original)
                self.restat(repos, 'a.txt', checked)
                touched.append(original)
            return repos.run(root, args)
        before = repos.heads()
        self.assertEqual(repos.fast_forward(runner), 'WORKTREE_UPDATE_REFUSED')
        self.assertEqual(touched, ['a0\n'])
        self.assertEqual(repos.heads(), before)
        self.assertEqual(repos.read(repos.canon, 'a.txt'), 'a0\n')
        folder = task_advance._ff_progress_dir(repos.canon)
        self.assertEqual(os.listdir(folder) if os.path.isdir(folder) else [], [])

    @staticmethod
    def index_view(repos):
        """What the index and tree show, read without refreshing or writing the index.

        Plain `git status` refreshes the index and writes the new stat data
        back, which would repair a stale entry by itself (review #3847 v1 F1).
        diff-files compares stat data only and never writes the index;
        `--no-optional-locks` keeps status from writing it either.
        """
        stat_dirty = repos.git(repos.canon, 'diff-files', '--name-only')
        status = repos.git(repos.canon, '--no-optional-locks', 'status', '--porcelain')
        return stat_dirty, status

    def drive_mid_read_tree_overlap(self, refresh):
        """Writer A pauses inside its first read-tree; writer B arrives and waits on the lock.

        While A is paused, a.txt holds a simulated partial update. It is then
        put back to its content with a stat change that is certain (restat).
        With refresh, the index's stat data is also brought back in line, as
        a real read-tree leaves it; without refresh the index stays stale.
        Every check is recorded and asserted on the test thread.
        """
        repos = self.repos()
        self.merge(repos, 'm1', self.FIRST)
        second = {'b.txt': 'b-m2\n', 'two.txt': 't2\n'}
        m2 = self.merge(repos, 'm2', second)
        a_mid_read_tree = threading.Event()
        b_waiting_on_lock = threading.Event()
        outcome = {}
        orig_flock = fcntl.flock

        def runner_a(root, args):
            if args and args[0] == 'read-tree' and not a_mid_read_tree.is_set():
                # Simulate read-tree having modified a working-tree file while
                # .git/llmtool-ff-progress is active and read-tree has not finished.
                checked = os.stat(os.path.join(repos.canon, 'a.txt'))
                original = repos.read(repos.canon, 'a.txt')
                repos.write(repos.canon, 'a.txt', 'partial-update\n')
                a_mid_read_tree.set()
                outcome['b_waited'] = b_waiting_on_lock.wait(timeout=10)
                # Undo the content; the stat change is made certain.
                repos.write(repos.canon, 'a.txt', original)
                self.restat(repos, 'a.txt', checked)
                outcome['content_restored'] = repos.read(repos.canon, 'a.txt') == original
                outcome['before_refresh'] = self.index_view(repos)
                if refresh:
                    repos.git(repos.canon, 'update-index', '-q', '--refresh')
                outcome['at_read_tree'] = self.index_view(repos)
            return repos.run(root, args)

        b_thread = threading.Thread(
            target=lambda: outcome.__setitem__('b', repos.fast_forward()))

        def flock_hook(fd, op):
            if threading.current_thread() is b_thread and op == fcntl.LOCK_EX:
                b_waiting_on_lock.set()
            return orig_flock(fd, op)

        with patch.object(task_advance.fcntl, 'flock', side_effect=flock_hook):
            a_thread = threading.Thread(
                target=lambda: outcome.__setitem__('a', repos.fast_forward(runner_a)))
            a_thread.start()
            self.assertTrue(a_mid_read_tree.wait(timeout=10),
                            'writer A must reach read-tree')
            b_thread.start()
            a_thread.join(timeout=10)
            b_thread.join(timeout=10)
        self.assertFalse(a_thread.is_alive())
        self.assertFalse(b_thread.is_alive())
        self.assertTrue(outcome.get('b_waited'),
                        'writer B must reach the writer lock while A is mid-read-tree')
        self.assertTrue(outcome.get('content_restored'))
        # The precondition is certain: before any refresh the index entry is
        # stale (stat only) while the content is A's checked content.
        self.assertEqual(outcome.get('before_refresh'), ('a.txt', ''))
        return repos, m2, second, outcome

    def test_concurrent_writer_mid_read_tree_dirty_tree_still_succeeds(self):
        """Review #3768 v2 F1: a second writer arriving mid-read-tree waits and succeeds.

        Issue #3834: the simulated partial update is undone in full, content
        and the index's stat data, before A's real read-tree runs. The check
        that it is undone reads the index without refreshing it, so only the
        explicit refresh can bring it back in line (review #3847 v1 F1).
        """
        repos, m2, second, outcome = self.drive_mid_read_tree_overlap(refresh=True)
        self.assertEqual(outcome.get('at_read_tree'), ('', ''))
        self.assertIsNone(outcome.get('a'))
        self.assertIsNone(outcome.get('b'))
        self.assert_at_origin_main(repos, m2, second, 'mid-read-tree overlap')

    def test_concurrent_writer_case_without_the_index_refresh_refuses(self):
        """Issue #3834 cause, in the overlap test itself: the failing case is certain.

        The same run with the simulation's stat change left in the index makes
        A's read-tree refuse WORKTREE_UPDATE_REFUSED every time. That is the
        product failing closed on a file touched inside A's own run, which a
        real second writer never does (it waits on the writer lock); it is the
        test's simulation, not the product, that the refresh above makes whole.
        """
        _repos, _m2, _second, outcome = self.drive_mid_read_tree_overlap(refresh=False)
        self.assertEqual(outcome.get('at_read_tree'), ('a.txt', ''))
        self.assertEqual(outcome.get('a'), 'WORKTREE_UPDATE_REFUSED')

    def test_writer_lock_acquisition_failure_refuses_without_running_git(self):
        """A symlink lock or OSError from open/flock must fail closed without running git."""
        lock_name = task_advance._FF_LOCK_NAME
        orig_open = os.open

        def open_raises(path, flags, mode=0o777):
            if os.path.basename(path) == lock_name:
                raise OSError('open refused')
            return orig_open(path, flags, mode)

        for kind in ('symlink', 'open_oserror', 'flock_oserror'):
            with self.subTest(kind):
                repos = self.repos()
                target = repos.publish_c2()
                before = repos.heads()
                git_calls = []

                def counting_runner(root, args):
                    git_calls.append(list(args))
                    return repos.run(root, args)

                lock_path = os.path.join(repos.canon, '.git', lock_name)
                result = {'step': 'MERGED', 'codes': []}
                d6 = {'common_dir': os.path.join(repos.canon, '.git')}

                with contextlib.ExitStack() as stack:
                    if kind == 'symlink':
                        os.symlink(os.path.join(repos.canon, 'a.txt'), lock_path)
                    elif kind == 'open_oserror':
                        stack.enter_context(patch.object(
                            task_advance.os, 'open', side_effect=open_raises))
                    elif kind == 'flock_oserror':
                        stack.enter_context(patch.object(
                            task_advance.fcntl, 'flock', side_effect=OSError('flock refused')))
                    task_advance._fast_forward_after_merge(result, d6, counting_runner)

                self.assertEqual(result, {'step': 'MERGED', 'codes': [CODE],
                                          REASON_KEY: 'UNKNOWN'})
                self.assertEqual(git_calls, [])
                self.assertEqual(repos.heads(), before)
                self.assertEqual(repos.heads()['refs/heads/main'], repos.c1)
                if kind == 'symlink':
                    os.unlink(lock_path)
                # Lock state (_FF_ACTIVE_RUNS) was cleaned up so a subsequent run succeeds.
                self.assertIsNone(repos.fast_forward())
                self.assertEqual(repos.heads()['refs/heads/main'], target)


class FastForwardAttemptsEndTests(_Base):
    """A new attempt runs only after main or the working tree was seen to move."""

    @staticmethod
    def counting(repos, inner=None):
        calls = []

        def run(root, args):
            if args and args[0] == 'ls-remote':
                calls.append(1)
            return (inner or repos.run)(root, args)
        return run, calls

    def test_a_refusal_with_nothing_moving_runs_one_attempt(self):
        def dirty(repos):
            repos.write(repos.canon, 'a.txt', 'local edit\n')

        def not_on_main(repos):
            repos.git(repos.canon, 'checkout', '-q', '--detach')

        def not_fast_forward(repos):
            repos.write(repos.canon, 'b.txt', 'b local commit\n')
            repos.git(repos.canon, 'commit', '-q', '-am', 'local only')

        def fetch_failed(repos):
            repos.git(repos.canon, 'remote', 'set-url', 'origin',
                      os.path.join(os.path.dirname(repos.origin), 'missing.git'))
        for prepare, reason in ((dirty, 'DIRTY'), (not_on_main, 'NOT_ON_MAIN'),
                                (not_fast_forward, 'NOT_FAST_FORWARD'),
                                (fetch_failed, 'FETCH_FAILED')):
            with self.subTest(reason):
                repos = self.repos()
                repos.publish_c2()
                prepare(repos)
                before = repos.heads()
                runner, calls = self.counting(repos)
                result = {'step': 'MERGED', 'codes': []}
                task_advance._fast_forward_after_merge(
                    result, {'common_dir': os.path.join(repos.canon, '.git')}, runner)
                # Reported once, with its reason; one attempt only.
                self.assertEqual(result, {'step': 'MERGED', 'codes': [CODE],
                                          REASON_KEY: reason})
                self.assertEqual(len(calls), 1)
                self.assertEqual(repos.heads(), before)

    def test_main_moved_forward_gives_one_new_attempt_then_the_refusal_stands(self):
        repos = self.repos()
        repos.publish_c2()
        moved = []

        def inner(root, args):
            if args and args[0] == 'update-ref' and not moved:
                # Another writer moves main forward to a commit that is not
                # origin's: same tree as c1, so the working tree stays clean.
                tree = repos.git(repos.canon, 'rev-parse', f'{repos.c1}^{{tree}}')
                side = repos.git(repos.canon, 'commit-tree', tree, '-p', repos.c1,
                                 '-m', 'side')
                repos.git(repos.canon, 'update-ref', 'refs/heads/main', side, repos.c1)
                moved.append(side)
            return repos.run(root, args)
        runner, calls = self.counting(repos, inner)
        self.assertEqual(repos.fast_forward(runner), 'NOT_FAST_FORWARD')
        self.assertEqual(len(calls), 2)
        self.assertEqual(repos.heads()['refs/heads/main'], moved[0])
        self.assertEqual(repos.status(), '')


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
        self.assertEqual(result[REASON_KEY], 'DIRTY')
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
                self.assertEqual(result.get(REASON_KEY), reason)

    def test_a_refused_merge_does_not_fast_forward(self):
        refused = {'step': 'MERGE_REFUSED', 'codes': ['MERGE_REVIEW_NOT_PASS'], 'result': None}
        result, fast = self.drive(self.record(), merged_pr=False, fast_forward=None,
                                  merge_once=refused)
        fast.assert_not_called()
        self.assertEqual(result['step'], 'MERGE_REFUSED')
        self.assertEqual(result['codes'], ['MERGE_REVIEW_NOT_PASS'])


if __name__ == '__main__':
    unittest.main()
