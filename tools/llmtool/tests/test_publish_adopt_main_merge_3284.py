"""#3284: publish adopts a clean trusted-main merge on the remote PR head.

Uses real temporary git repositories (a bare origin, a remote work clone, and
a D6 clone) and real task_completion._developer_tip / _is_ancestor / git
commands. Only GitHub API reads, gh CLI, source_freshness._fetch_origin_main,
and D6 result recording are injected.

Test data (Owner #763 A): plain prose and SHA digests only; no credential-shaped
strings.
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import source_freshness, task_advance, task_completion
from llmtool.errors import LLMToolError


TASK_ID = 'a' * 32
RUN_ID = 'b' * 32
EXECUTOR = 'executor-3284'
BRANCH = 'feat/task-3284'
PR = 3284


def _git(cwd, *args, check=True):
    proc = subprocess.run(
        ['/usr/bin/git', *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if check and proc.returncode != 0:
        raise AssertionError(f'git {args} failed: {proc.stderr}')
    return proc.stdout.strip()


class PublishAdoptMainMergeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.origin = base / 'origin.git'
        self.remote_work = base / 'remote_work'
        self.d6_root = base / 'd6_root'

        _git(base, 'init', '--bare', '-b', 'main', str(self.origin))
        _git(base, 'clone', str(self.origin), str(self.remote_work))
        _git(self.remote_work, 'config', 'user.name', 'Main Author')
        _git(self.remote_work, 'config', 'user.email', 'main@example.invalid')
        _git(self.remote_work, 'config', 'commit.gpgsign', 'false')

        (self.remote_work / 'allowed.py').write_text('# base\n', encoding='utf-8')
        (self.remote_work / 'other.py').write_text('# other\n', encoding='utf-8')
        _git(self.remote_work, 'add', 'allowed.py', 'other.py')
        _git(self.remote_work, 'commit', '-m', 'initial main')
        _git(self.remote_work, 'push', 'origin', 'main')
        self.main_v1 = _git(self.remote_work, 'rev-parse', 'HEAD')

        _git(base, 'clone', str(self.origin), str(self.d6_root))
        _git(self.d6_root, 'config', 'user.name', 'Developer')
        _git(self.d6_root, 'config', 'user.email', 'dev@example.invalid')
        _git(self.d6_root, 'config', 'commit.gpgsign', 'false')
        _git(self.d6_root, 'checkout', '-b', BRANCH)
        (self.d6_root / 'allowed.py').write_text('# base\n# dev change\n', encoding='utf-8')
        _git(self.d6_root, 'add', 'allowed.py')
        _git(self.d6_root, 'commit', '-m', 'developer commit')
        _git(self.d6_root, 'push', 'origin', f'HEAD:refs/heads/{BRANCH}')
        self.local_head = _git(self.d6_root, 'rev-parse', 'HEAD')

        _git(self.remote_work, 'checkout', 'main')
        (self.remote_work / 'main_extra.py').write_text('# main update\n', encoding='utf-8')
        _git(self.remote_work, 'add', 'main_extra.py')
        _git(self.remote_work, 'commit', '-m', 'advance main')
        _git(self.remote_work, 'push', 'origin', 'main')
        self.main_v2 = _git(self.remote_work, 'rev-parse', 'HEAD')

        self.git_calls = []
        self.recorded_heads = []
        self.remote_pr_head = self.local_head

        def fake_fetch_main(root):
            _git(root, 'fetch', '--no-tags', 'origin', 'refs/heads/main')

        patcher = patch.object(source_freshness, '_fetch_origin_main', side_effect=fake_fetch_main)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _d6_snapshot(self, *, dirty=False):
        return {
            'root': str(self.d6_root),
            'common_dir': str(self.d6_root / '.git'),
            'task_id': EXECUTOR,
            'branch': BRANCH,
            'result_head': self.local_head,
            'recorded_result_head': self.local_head,
            'dirty': dirty,
            'state': 'DIRTY' if dirty else 'CLEAN',
        }

    def _record(self):
        return {
            'task_id': TASK_ID,
            'run_id': RUN_ID,
            'developer': {
                'state': 'DEVELOPER_RESPONDED',
                'source_sha': self.main_v1,
                'write_paths': ['allowed.py'],
            },
            'completion': {
                'executor_task_id': EXECUTOR,
                'state': 'WAITING_REVIEW',
                'evidence': {'result': {'result_head': self.local_head}},
            },
            'published_pr': {'pr': PR, 'head_sha': self.local_head},
            'review_dispatch_claim': [
                {'pr': PR, 'head_sha': self.local_head, 'version': 1, 'state': 'COMPLETED'},
            ],
            'completion_events': [
                {'source': 'REVIEWER', 'source_sha': self.local_head,
                 'version': 1, 'outcome': 'REVIEW_PASS'},
            ],
            'review_repair_claims': [],
            'remote_test_outcomes': [],
        }

    def _git_runner(self):
        def run(root, args):
            self.git_calls.append(list(args))
            return subprocess.run(
                ['/usr/bin/git', *args],
                cwd=root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=30,
            )
        return run

    def _gh_runner(self):
        def run(_root, args):
            if args[:2] == ['pr', 'list']:
                payload = json.dumps([{'number': PR, 'headRefOid': self.remote_pr_head}]).encode('utf-8')
                return subprocess.CompletedProcess(['gh', *args], 0, stdout=payload, stderr=b'')
            raise AssertionError(f'unexpected gh call: {args}')
        return run

    def _record_result(self, *, task_id, canonical_root, root, write_paths=None):
        head = _git(root, 'rev-parse', 'HEAD')
        self.recorded_heads.append(head)
        return head

    def _push_clean_main_merge(self):
        _git(self.remote_work, 'fetch', 'origin', BRANCH)
        _git(self.remote_work, 'checkout', '-B', BRANCH, 'FETCH_HEAD')
        _git(self.remote_work, 'merge', '--no-ff', self.main_v2, '-m', "Merge branch 'main'")
        _git(self.remote_work, 'push', 'origin', f'HEAD:refs/heads/{BRANCH}')
        self.remote_pr_head = _git(self.remote_work, 'rev-parse', 'HEAD')
        return self.remote_pr_head

    def _publish(self, *, dirty=False, main_response=None):
        def github_get(path):
            if path == 'git/ref/heads/main':
                if isinstance(main_response, Exception):
                    raise main_response
                return main_response or {
                    'ref': 'refs/heads/main',
                    'object': {'type': 'commit', 'sha': self.main_v2},
                }
            raise AssertionError(f'unexpected github_get: {path}')

        with patch.object(task_completion, '_github_get', side_effect=github_get):
            return task_advance._publish_task(
                self._record(),
                self._d6_snapshot(dirty=dirty),
                EXECUTOR,
                git_runner=self._git_runner(),
                gh_runner=self._gh_runner(),
                record_result_call=self._record_result,
            )

    def test_clean_merge_from_main_is_adopted_and_re_review_requested(self):
        new_head = self._push_clean_main_merge()
        result = self._publish()
        self.assertEqual(result, {'pr': PR, 'head': new_head})
        self.assertEqual(_git(self.d6_root, 'rev-parse', 'HEAD'), new_head)
        self.assertEqual(self.recorded_heads, [new_head])
        self.assertIn(
            ['-c', 'gc.auto=0', '-c', 'maintenance.auto=0', 'fetch', '--no-tags', 'origin', new_head],
            self.git_calls,
        )
        self.assertIn(['merge', '--ff-only', new_head], self.git_calls)
        self.assertFalse(any(call and call[0] == 'push' for call in self.git_calls))

        # After adoption, the old review claim no longer covers the new head, so
        # decide() asks for a new review (or EC2 before it) at the new head.
        record = self._record()
        record['published_pr'] = {'pr': PR, 'head_sha': new_head}
        d6_after = self._d6_snapshot()
        d6_after['result_head'] = new_head
        d6_after['recorded_result_head'] = new_head
        pr_after = {'number': PR, 'state': 'open', 'merged': False, 'head': {'sha': new_head}}
        related = {'events': record['completion_events'], 'repair_claims': []}
        self.assertEqual(task_advance.decide(record, d6_after, pr_after, related), 'RUN_REMOTE_TEST')
        self.assertEqual(
            task_advance.decide(record, d6_after, pr_after, related, docs_only=True),
            'DISPATCH_REVIEW',
        )

    def test_remote_developer_commit_is_refused(self):
        _git(self.remote_work, 'fetch', 'origin', BRANCH)
        _git(self.remote_work, 'checkout', '-B', BRANCH, 'FETCH_HEAD')
        (self.remote_work / 'allowed.py').write_text('# remote dev commit\n', encoding='utf-8')
        _git(self.remote_work, 'add', 'allowed.py')
        _git(self.remote_work, 'commit', '-m', 'remote developer commit')
        _git(self.remote_work, 'push', 'origin', f'HEAD:refs/heads/{BRANCH}')
        self.remote_pr_head = _git(self.remote_work, 'rev-parse', 'HEAD')

        with self.assertRaises(task_advance._PublishRefusal) as ctx:
            self._publish()
        self.assertEqual(ctx.exception.code, 'PUBLISH_NON_FAST_FORWARD')
        self.assertEqual(_git(self.d6_root, 'rev-parse', 'HEAD'), self.local_head)
        self.assertEqual(self.recorded_heads, [])

    def test_merge_with_resolution_path_is_refused(self):
        _git(self.remote_work, 'checkout', 'main')
        (self.remote_work / 'allowed.py').write_text('# base\n# main conflict\n', encoding='utf-8')
        _git(self.remote_work, 'add', 'allowed.py')
        _git(self.remote_work, 'commit', '-m', 'conflicting main')
        _git(self.remote_work, 'push', 'origin', 'main')
        self.main_v2 = _git(self.remote_work, 'rev-parse', 'HEAD')

        _git(self.remote_work, 'fetch', 'origin', BRANCH)
        _git(self.remote_work, 'checkout', '-B', BRANCH, 'FETCH_HEAD')
        merge_proc = subprocess.run(
            ['/usr/bin/git', 'merge', '--no-ff', self.main_v2, '-m', 'Merge main with conflict'],
            cwd=self.remote_work,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertNotEqual(merge_proc.returncode, 0)
        (self.remote_work / 'allowed.py').write_text('# base\n# resolved\n', encoding='utf-8')
        _git(self.remote_work, 'add', 'allowed.py')
        _git(self.remote_work, 'commit', '--no-edit')
        _git(self.remote_work, 'push', 'origin', f'HEAD:refs/heads/{BRANCH}')
        self.remote_pr_head = _git(self.remote_work, 'rev-parse', 'HEAD')

        with self.assertRaises(task_advance._PublishRefusal) as ctx:
            self._publish()
        self.assertEqual(ctx.exception.code, 'PUBLISH_NON_FAST_FORWARD')
        self.assertEqual(_git(self.d6_root, 'rev-parse', 'HEAD'), self.local_head)
        self.assertEqual(self.recorded_heads, [])

    def test_untrusted_second_parent_is_refused(self):
        _git(self.remote_work, 'checkout', '-b', 'untrusted-side', self.main_v1)
        (self.remote_work / 'untrusted.py').write_text('# untrusted\n', encoding='utf-8')
        _git(self.remote_work, 'add', 'untrusted.py')
        _git(self.remote_work, 'commit', '-m', 'untrusted side')
        untrusted_sha = _git(self.remote_work, 'rev-parse', 'HEAD')

        _git(self.remote_work, 'fetch', 'origin', BRANCH)
        _git(self.remote_work, 'checkout', '-B', BRANCH, 'FETCH_HEAD')
        _git(self.remote_work, 'merge', '--no-ff', untrusted_sha, '-m', 'Merge untrusted')
        _git(self.remote_work, 'push', 'origin', f'HEAD:refs/heads/{BRANCH}')
        self.remote_pr_head = _git(self.remote_work, 'rev-parse', 'HEAD')

        with self.assertRaises(task_advance._PublishRefusal) as ctx:
            self._publish()
        self.assertEqual(ctx.exception.code, 'PUBLISH_NON_FAST_FORWARD')
        self.assertEqual(_git(self.d6_root, 'rev-parse', 'HEAD'), self.local_head)
        self.assertEqual(self.recorded_heads, [])

    def test_dirty_d6_is_refused(self):
        self._push_clean_main_merge()
        (self.d6_root / 'allowed.py').write_text('# base\n# dirty local edit\n', encoding='utf-8')

        with self.assertRaises(task_advance._PublishRefusal) as ctx:
            self._publish(dirty=True)
        self.assertEqual(ctx.exception.code, 'PUBLISH_NON_FAST_FORWARD')
        self.assertEqual(_git(self.d6_root, 'rev-parse', 'HEAD'), self.local_head)
        self.assertEqual(self.recorded_heads, [])

    def test_authenticated_main_read_failure_is_refused(self):
        self._push_clean_main_merge()
        with self.assertRaises(task_advance._PublishRefusal) as ctx:
            self._publish(main_response=LLMToolError('github unavailable'))
        self.assertEqual(ctx.exception.code, 'PUBLISH_NON_FAST_FORWARD')
        self.assertEqual(_git(self.d6_root, 'rev-parse', 'HEAD'), self.local_head)
        self.assertEqual(self.recorded_heads, [])

    def test_remote_head_equal_to_d6_head_is_unchanged(self):
        result = self._publish()
        self.assertEqual(result, {'pr': PR, 'head': self.local_head})
        self.assertEqual(_git(self.d6_root, 'rev-parse', 'HEAD'), self.local_head)
        self.assertEqual(self.recorded_heads, [])
        self.assertFalse(any(call and (call[0] in ('fetch', 'merge', 'push') or 'fetch' in call)
                             for call in self.git_calls))


if __name__ == '__main__':
    unittest.main()
