"""#1019: task advance fast-forwards the installed (canonical) checkout after a merge.

Real-git tests drive task_advance._installed_checkout_update against a local
bare origin, a canonical checkout and a second clone that publishes the new
main. Wiring tests drive advance to MERGED and to the stored-merge replay with
the update replaced by a mock, so no test here touches a real installed checkout
through advance.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import task_advance

# Other test modules replace this name while they run; keep the real one.
_REAL_UPDATE = task_advance._installed_checkout_update
FAILED = 'INSTALLED_CHECKOUT_FAST_FORWARD_FAILED'


def _git_env():
    env = {k: v for k, v in os.environ.items()
           if not k.startswith('GIT_') or k in ('GIT_EXEC_PATH',)}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0',
        GIT_AUTHOR_NAME='autoff test', GIT_AUTHOR_EMAIL='autoff@example.invalid',
        GIT_COMMITTER_NAME='autoff test', GIT_COMMITTER_EMAIL='autoff@example.invalid')
    return env


ENV = _git_env()


def _run_git(cwd, *args, check=True):
    result = subprocess.run(['git', *args], cwd=cwd, env=ENV, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
                            timeout=60)
    if check and result.returncode != 0:
        raise AssertionError(f'git {args} failed: {result.stderr.decode(errors="replace")}')
    return result.stdout.decode().strip()


class RealGitAutoFastForwardTests(unittest.TestCase):
    """The update against real git repositories."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.origin = str(base / 'origin.git')
        self.canonical = str(base / 'canonical')
        self.other = str(base / 'other')
        os.mkdir(self.origin)
        _run_git(self.origin, 'init', '-q', '--bare')
        _run_git(self.origin, 'symbolic-ref', 'HEAD', 'refs/heads/main')
        os.mkdir(self.canonical)
        _run_git(self.canonical, 'init', '-q')
        _run_git(self.canonical, 'symbolic-ref', 'HEAD', 'refs/heads/main')
        self.write(self.canonical, 'a.txt', 'one\n')
        self.write(self.canonical, '.gitignore', 'ignored.log\n')
        _run_git(self.canonical, 'add', '.')
        _run_git(self.canonical, 'commit', '-q', '-m', 'one')
        _run_git(self.canonical, 'remote', 'add', 'origin', self.origin)
        _run_git(self.canonical, 'push', '-q', 'origin', 'main')
        _run_git(self.canonical, 'branch', 'feature')
        _run_git(str(base), 'clone', '-q', self.origin, self.other)
        self.old = self.rev('refs/heads/main')
        self.common_dir = os.path.join(self.canonical, '.git')
        self.heads_before = self.heads()

    @staticmethod
    def write(root, name, text):
        path = os.path.join(root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write(text)

    def read(self, name):
        with open(os.path.join(self.canonical, name), encoding='utf-8') as handle:
            return handle.read()

    def rev(self, ref):
        return _run_git(self.canonical, 'rev-parse', ref)

    def heads(self):
        return _run_git(self.canonical, 'for-each-ref', '--format=%(refname) %(objectname)',
                        'refs/heads')

    def head_ref(self):
        return _run_git(self.canonical, 'symbolic-ref', 'HEAD')

    def publish(self, files):
        """Commit files in the second clone and push them to origin main."""
        for name, text in files.items():
            self.write(self.other, name, text)
        _run_git(self.other, 'add', '-f', '.')
        _run_git(self.other, 'commit', '-q', '-m', 'new')
        _run_git(self.other, 'push', '-q', 'origin', 'main')
        return _run_git(self.other, 'rev-parse', 'HEAD')

    def runner(self, hooks=None):
        """A git runner; a hook runs once, right before the first call of its command."""
        pending = dict(hooks or {})
        calls = []

        def run(root, args):
            calls.append(list(args))
            hook = pending.pop(args[0], None)
            if hook is not None:
                hook()
            return subprocess.run(['git', *args], cwd=root, env=ENV,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, check=False, timeout=60)
        run.calls = calls
        return run

    def update(self, hooks=None):
        return _REAL_UPDATE(self.common_dir, git_runner=self.runner(hooks))

    def switch_to_feature(self):
        _run_git(self.canonical, 'checkout', '-q', 'feature')

    def assert_nothing_changed(self):
        self.assertEqual(self.heads(), self.heads_before)

    def test_fast_forwards_main_and_the_working_tree(self):
        new = self.publish({'b.txt': 'new\n'})
        self.assertIsNone(self.update())
        self.assertEqual(self.rev('refs/heads/main'), new)
        self.assertEqual(self.head_ref(), 'refs/heads/main')
        self.assertEqual(self.read('b.txt'), 'new\n')
        self.assertEqual(_run_git(self.canonical, 'status', '--porcelain'), '')
        self.assertEqual(_run_git(self.canonical, 'diff', '--cached', '--name-only'), '')
        self.assertEqual(self.rev('refs/heads/feature'), self.old)

    def test_a_current_main_changes_nothing(self):
        self.assertIsNone(self.update())
        self.assert_nothing_changed()

    def test_branch_switch_right_before_the_update_moves_no_other_branch(self):
        # Acceptance: the canonical checkout is on `feature` (an ancestor of the
        # fetched SHA) immediately before the update. No branch other than main
        # moves, and the run reports the failure.
        new = self.publish({'b.txt': 'new\n'})
        ancestor = subprocess.run(
            ['git', 'merge-base', '--is-ancestor', self.rev('refs/heads/feature'), new],
            cwd=self.other, env=ENV, stdin=subprocess.DEVNULL, check=False, timeout=60)
        self.assertEqual(ancestor.returncode, 0)
        runner = self.runner({'update-ref': self.switch_to_feature})
        self.assertEqual(_REAL_UPDATE(self.common_dir, git_runner=runner), FAILED)
        self.assertEqual(self.rev('refs/heads/feature'), self.old)
        self.assertEqual(self.head_ref(), 'refs/heads/feature')
        self.assert_nothing_changed()
        self.assertFalse(os.path.exists(os.path.join(self.canonical, 'b.txt')))

    def test_branch_switch_after_the_head_check_moves_no_other_branch(self):
        self.publish({'b.txt': 'new\n'})
        self.assertEqual(self.update({'status': self.switch_to_feature}), FAILED)
        self.assertEqual(self.head_ref(), 'refs/heads/feature')
        self.assert_nothing_changed()

    def test_branch_switch_right_before_read_tree_is_reported_and_undone(self):
        # The HEAD check before read-tree has passed; the switch lands in the
        # gap before read-tree, which then succeeds on the other branch's index.
        self.publish({'b.txt': 'new\n'})
        runner = self.runner({'read-tree': self.switch_to_feature})
        self.assertEqual(_REAL_UPDATE(self.common_dir, git_runner=runner), FAILED)
        self.assertEqual(self.head_ref(), 'refs/heads/feature')
        self.assert_nothing_changed()
        self.assertEqual(self.rev('refs/heads/main'), self.old)
        self.assertEqual(self.rev('refs/heads/feature'), self.old)
        self.assertFalse(os.path.exists(os.path.join(self.canonical, 'b.txt')))
        self.assertEqual(_run_git(self.canonical, 'status', '--porcelain'), '')
        self.assertEqual(_run_git(self.canonical, 'diff', '--cached', '--name-only'), '')

    def test_main_moved_meanwhile_changes_no_branch(self):
        self.publish({'b.txt': 'new\n'})
        moved = []

        def move_main():
            _run_git(self.canonical, 'commit', '-q', '--allow-empty', '-m', 'moved')
            moved.append(self.rev('refs/heads/main'))
        self.assertEqual(self.update({'update-ref': move_main}), FAILED)
        self.assertEqual(self.rev('refs/heads/main'), moved[0])
        self.assertEqual(self.rev('refs/heads/feature'), self.old)
        self.assertFalse(os.path.exists(os.path.join(self.canonical, 'b.txt')))

    def test_head_not_on_main_changes_no_branch(self):
        self.publish({'b.txt': 'new\n'})
        self.switch_to_feature()
        self.assertEqual(self.update(), FAILED)
        self.assert_nothing_changed()
        self.assertEqual(self.head_ref(), 'refs/heads/feature')

    def test_detached_head_changes_no_branch(self):
        self.publish({'b.txt': 'new\n'})
        _run_git(self.canonical, 'checkout', '-q', '--detach')
        self.assertEqual(self.update(), FAILED)
        self.assert_nothing_changed()

    def test_a_modified_tracked_file_is_refused_and_kept(self):
        self.publish({'b.txt': 'new\n'})
        self.write(self.canonical, 'a.txt', 'local edit\n')
        self.assertEqual(self.update(), FAILED)
        self.assertEqual(self.read('a.txt'), 'local edit\n')
        self.assert_nothing_changed()

    def test_an_untracked_file_in_the_way_is_refused_and_kept(self):
        self.publish({'b.txt': 'new\n'})
        self.write(self.canonical, 'b.txt', 'local file\n')
        self.assertEqual(self.update(), FAILED)
        self.assertEqual(self.read('b.txt'), 'local file\n')
        self.assert_nothing_changed()

    def test_an_untracked_file_created_after_the_checks_is_never_overwritten(self):
        self.publish({'b.txt': 'new\n'})

        def create_local():
            self.write(self.canonical, 'b.txt', 'late local file\n')
        self.assertEqual(self.update({'read-tree': create_local}), FAILED)
        self.assertEqual(self.read('b.txt'), 'late local file\n')
        # The swap is undone: main is where it was.
        self.assert_nothing_changed()

    def test_an_ignored_file_in_the_way_is_refused_and_kept(self):
        self.publish({'ignored.log': 'tracked upstream\n'})
        self.write(self.canonical, 'ignored.log', 'local ignored\n')
        self.assertEqual(_run_git(self.canonical, 'status', '--porcelain'), '')
        self.assertEqual(self.update(), FAILED)
        self.assertEqual(self.read('ignored.log'), 'local ignored\n')
        self.assert_nothing_changed()

    def test_an_ignored_file_that_is_a_parent_of_a_new_path_is_refused_and_kept(self):
        self.publish({'ignored.log/inner.txt': 'tracked upstream\n'})
        self.write(self.canonical, 'ignored.log', 'local ignored\n')
        self.assertEqual(self.update(), FAILED)
        self.assertEqual(self.read('ignored.log'), 'local ignored\n')
        self.assert_nothing_changed()

    def test_an_unrelated_ignored_file_is_left_alone(self):
        new = self.publish({'b.txt': 'new\n'})
        self.write(self.canonical, 'ignored.log', 'local ignored\n')
        self.assertIsNone(self.update())
        self.assertEqual(self.rev('refs/heads/main'), new)
        self.assertEqual(self.read('ignored.log'), 'local ignored\n')

    def test_a_main_that_is_not_a_fast_forward_is_refused(self):
        self.write(self.canonical, 'local.txt', 'local\n')
        _run_git(self.canonical, 'add', 'local.txt')
        _run_git(self.canonical, 'commit', '-q', '-m', 'local only')
        local = self.rev('refs/heads/main')
        self.heads_before = self.heads()
        self.publish({'b.txt': 'new\n'})
        self.assertEqual(self.update(), FAILED)
        self.assertEqual(self.rev('refs/heads/main'), local)
        self.assert_nothing_changed()

    def test_a_failed_fetch_is_refused(self):
        self.publish({'b.txt': 'new\n'})
        _run_git(self.canonical, 'remote', 'set-url', 'origin',
                 os.path.join(os.path.dirname(self.origin), 'missing.git'))
        self.assertEqual(self.update(), FAILED)
        self.assert_nothing_changed()

    def test_only_main_is_ever_written(self):
        self.publish({'b.txt': 'new\n'})
        runner = self.runner()
        self.assertIsNone(_REAL_UPDATE(self.common_dir, git_runner=runner))
        writes = [args for args in runner.calls if args[0] in ('update-ref', 'checkout',
                                                               'merge', 'reset', 'branch')]
        self.assertEqual([args[0] for args in writes], ['update-ref'])
        self.assertEqual(writes[0][-3:], ['refs/heads/main', self.rev('refs/heads/main'),
                                          self.old])
        self.assertTrue(all('HEAD' not in args for args in writes))

    def test_a_missing_or_odd_common_dir_is_refused(self):
        for value in (None, '', 5, os.path.join(self.canonical, 'not-dot-git'),
                      os.path.join(self.canonical, 'missing', '.git')):
            with self.subTest(value=value):
                self.assertEqual(_REAL_UPDATE(value, git_runner=self.runner()), FAILED)

    def test_a_runner_that_raises_is_refused(self):
        def broken(_root, _args):
            raise OSError('no git')
        self.assertEqual(_REAL_UPDATE(self.common_dir, git_runner=broken), FAILED)


class AdvanceWiringTests(unittest.TestCase):
    """advance --merge calls the update after a merge and after a stored-merge replay."""

    HEAD = 'a' * 40
    TASK = 'task-autoff-1019'
    COMMON = '/canonical-autoff/.git'

    class Store:
        def __init__(self, record):
            self.record = dict(record)
            self.compare_and_updates = []
            self.updates = []

        def get(self, task_id):
            if task_id != self.record.get('task_id'):
                raise KeyError(task_id)
            return dict(self.record)

        def compare_and_update(self, task_id, expected=None, **fields):
            self.compare_and_updates.append((expected, fields))
            self.record.update(fields)
            return dict(self.record)

        def update(self, task_id, **fields):
            self.updates.append(fields)
            self.record.update(fields)
            return dict(self.record)

    def record(self, **changes):
        record = {'task_id': self.TASK, 'run_id': 'run-autoff',
                  'completion': {'executor_task_id': 'exec-autoff', 'evidence': {}},
                  'completion_events': [], 'review_repair_claims': [],
                  'review_dispatch_claim': []}
        record.update(changes)
        return record

    def d6(self):
        return {'root': '/d6-autoff', 'common_dir': self.COMMON, 'task_id': 'exec-autoff',
                'branch': 'b', 'result_head': self.HEAD, 'recorded_result_head': self.HEAD,
                'registered_result_head': self.HEAD, 'dirty': False, 'state': 'CLEAN'}

    def advance(self, *, replay, update):
        """Run advance --merge; update is the mock outcome of the installed-checkout update."""
        extra = {}
        if replay:
            extra['merge_attempt'] = {'pr': 17, 'head_sha': self.HEAD, 'state': 'MERGED'}
        store = self.Store(self.record(**extra))
        before = dict(store.record)
        pr = {'number': 17, 'head': {'sha': self.HEAD}, 'state': 'closed' if replay else 'open',
              'merged': replay}

        def github_get(path):
            return pr if path == 'pulls/17' else []

        def merged_once(**_kwargs):
            return {'step': 'MERGED', 'codes': [], 'result': {'pr': 17, 'head': self.HEAD}}
        with patch.object(task_advance, '_d6_snapshot', return_value=self.d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_merged_review_target', return_value=None), \
             patch.object(task_advance, '_merge_once', side_effect=merged_once) as merge, \
             patch.object(task_advance, '_installed_checkout_update',
                          return_value=update) as installed:
            result = task_advance.advance(task_id=self.TASK, store=store, pr_number=17,
                                          merge=True, github_get=github_get)
        return result, store, before, installed, merge

    def test_a_fresh_merge_updates_the_installed_checkout(self):
        result, store, _before, installed, merge = self.advance(replay=False, update=None)
        merge.assert_called_once()
        installed.assert_called_once_with(self.COMMON)
        self.assertEqual((result['step'], result['codes']), ('MERGED', []))

    def test_a_stored_merge_replay_updates_the_installed_checkout(self):
        result, _store, _before, installed, merge = self.advance(replay=True, update=None)
        merge.assert_not_called()
        installed.assert_called_once_with(self.COMMON)
        self.assertEqual((result['step'], result['codes']), ('MERGED', []))
        self.assertTrue(result['result']['replay'])

    def test_a_failed_update_only_appends_its_code(self):
        for replay in (False, True):
            with self.subTest(replay=replay):
                result, store, before, installed, _merge = self.advance(
                    replay=replay, update=FAILED)
                installed.assert_called_once_with(self.COMMON)
                self.assertEqual(result['step'], 'MERGED')
                self.assertEqual(result['next'], 'MERGED')
                self.assertEqual(result['codes'], [FAILED])
                self.assertEqual(result['result']['pr'], 17)
                self.assertEqual(result['result']['head'], self.HEAD)
                self.assertEqual(store.record, before)
                self.assertEqual((store.compare_and_updates, store.updates), ([], []))

    def test_the_code_is_appended_once_and_keeps_other_codes(self):
        result = {'step': 'MERGED', 'codes': ['MERGE_PROVENANCE_COMMENT_FAILED']}
        with patch.object(task_advance, '_installed_checkout_update', return_value=FAILED):
            task_advance._installed_checkout_after_merge(result, self.d6())
            task_advance._installed_checkout_after_merge(result, self.d6())
        self.assertEqual(result['codes'], ['MERGE_PROVENANCE_COMMENT_FAILED', FAILED])

    def test_a_d6_without_a_common_dir_is_refused_not_skipped(self):
        result = {'step': 'MERGED', 'codes': []}
        task_advance._installed_checkout_after_merge(result, {'root': '/d6-autoff'})
        self.assertEqual(result['codes'], [FAILED])


if __name__ == '__main__':
    unittest.main()
