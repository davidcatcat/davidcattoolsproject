"""#4147. Exercise advance against a local bare remote and real merge trees."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from llmtool import guidance_refresh as refresh, task_advance as advance, task_completion as tc


TASK = '1' * 32
SLUG = 'example/project'


class Store:
    def __init__(self, head):
        self.record = {
            'task_id': TASK, 'pm_session_id': 'session', 'run_id': '2' * 32,
            'developer': {'state': 'DEVELOPER_RESPONDED', 'write_paths': ['AGENTS.md']},
            'completion': {'executor_task_id': 'executor', 'state': 'WAITING_REVIEW'},
            'published_pr': {'pr': 17, 'head_sha': head},
            'completion_events': [], 'review_repair_claims': [], 'review_dispatch_claim': [],
        }

    def task_ids(self):
        return [TASK]

    def get(self, task_id):
        return self.record

    def check_external_action(self, task_id):
        pass

    def record_published_pr(self, task_id, pr, head):
        self.record['published_pr'] = {'pr': pr, 'head_sha': head}


class GuidanceConflictTests(unittest.TestCase):
    def runner(self, root, args):
        return subprocess.run(['git', *args], cwd=root, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True)

    def git(self, *args):
        result = self.runner(self.root, args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.decode().strip()

    def config(self):
        hashes = {p: hashlib.sha256((self.root / p).read_bytes()).hexdigest()
                  for p in ('AGENTS.md', 'CLAUDE.md')}
        return (json.dumps({'schema_version': 1, 'hashes': hashes, 'codex_only': []},
                           indent=2) + '\n').encode()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1')
        self.root = Path(temp.name).resolve() / 'work'
        self.root.mkdir()
        self.git('init', '-q', '-b', 'main')
        self.git('init', '-q', '--bare', '../remote')
        self.git('remote', 'add', 'origin', '../remote')
        self.git('config', 'user.name', 'test')
        self.git('config', 'user.email', 'test@example.invalid')
        for path in ('AGENTS.md', 'CLAUDE.md', 'shared'):
            (self.root / path).write_bytes(b'base\n')
        self.digest = self.root / refresh.CONFIG_REL_PATH
        self.digest.parent.mkdir(parents=True)
        self.digest.write_bytes(self.config())
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        self.source = self.git('rev-parse', 'HEAD')

    def branches(self, *, other=False, digest=True):
        if other:
            (self.root / 'shared').write_bytes(b'main\n')
        if digest:
            (self.root / 'CLAUDE.md').write_bytes(b'main guidance\n')
            self.digest.write_bytes(self.config())
        self.git('commit', '-qam', 'main change')
        self.main = self.git('rev-parse', 'HEAD')
        self.git('checkout', '-qb', 'task', self.source)
        if other:
            (self.root / 'shared').write_bytes(b'task\n')
        (self.root / 'AGENTS.md').write_bytes(b'task guidance\n')
        self.git('commit', '-qam', 'developer')
        self.developer = self.git('rev-parse', 'HEAD')
        self.old = refresh.refresh_guidance_hashes(
            root=self.root, head=self.developer, write_paths=['AGENTS.md'],
            task_commits=[(self.developer, [self.source])], git_runner=self.runner)['head']
        self.git('push', '-q', 'origin', 'task', 'main')
        self.store = Store(self.old)
        self.recorded = []

    def step(self, number=17, plan=False):
        snapshot = tc.collect_git_snapshot(str(self.root))
        d6 = dict(root=snapshot.root, common_dir=snapshot.common_dir, branch='task',
                  result_head=snapshot.head, recorded_result_head=self.old,
                  state='CLEAN' if snapshot.clean else 'DIRTY', dirty=not snapshot.clean,
                  task_id='executor')
        repo = {'full_name': SLUG}
        pr = {'number': 17, 'state': 'open', 'merged': False, 'mergeable_state': 'dirty',
              'head': {'sha': self.old, 'ref': 'task', 'repo': repo},
              'base': {'ref': 'main', 'repo': repo}}
        with patch.object(advance, '_d6_snapshot', return_value=d6), \
                patch.object(tc, '_trusted_slug', return_value=SLUG), \
                patch.object(tc, 'read_authenticated_main_sha', return_value=self.main):
            entry = advance.plan_advance if plan else advance.advance
            return entry(task_id=TASK, store=self.store, pr_number=number,
                         github_get=lambda path: pr if path == 'pulls/17' else [],
                         publish_git_runner=self.runner,
                         record_result_call=lambda **kw: self.recorded.append(
                             self.git('rev-parse', 'HEAD')))

    def remote(self):
        return self.git('ls-remote', 'origin', 'refs/heads/task').split()[0]

    def test_publish_and_attribute(self):
        self.branches()
        self.assertEqual(self.step(None)['next'], f'llmtool task advance {TASK} --pr 17')
        self.assertEqual(self.step(plan=True)['step'], 'RESOLVE_GUIDANCE')
        self.assertEqual(self.remote(), self.old)
        result = self.step()
        self.assertEqual(result.get('step'), 'RESOLVE_GUIDANCE', result)
        head = self.git('rev-parse', 'HEAD')
        self.assertEqual(self.recorded, [head])
        self.assertEqual(self.store.record['published_pr']['head_sha'], head)
        self.assertEqual(self.remote(), head)
        self.assertEqual(self.git('show', '-s', '--format=%P', 'HEAD^'),
                         f'{self.old} {self.main}')
        self.assertEqual(self.git('diff', '--name-only', self.old, head).splitlines(),
                         ['CLAUDE.md', refresh.CONFIG_REL_PATH])
        self.assertEqual(self.git('diff', self.main, head, '--', 'CLAUDE.md'), '')
        self.assertEqual(self.digest.read_bytes(), self.config())
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertEqual(tc._developer_tip(str(self.root), self.old, head, self.main), self.old)
        self.assertEqual(tc._developer_tip(str(self.root), self.source, head, self.main),
                         self.developer)
        self.assertEqual(tc._developer_changed_paths(str(self.root), self.source, head, self.main),
                         ('AGENTS.md',))
        # Only the complete pair is adoptable. The merge alone has a stale digest.
        intermediate = self.git('rev-parse', 'HEAD^')
        self.assertEqual(tc._developer_tip(str(self.root), self.old, intermediate, self.main),
                         intermediate)
        record = self.store.record
        record['review_dispatch_claim'] = [
            {'pr': 17, 'head_sha': self.old, 'state': 'COMPLETED', 'version': 1}]
        record['remote_test_outcomes'] = [
            {'result': 'ADMISSION_DENIED', 'code': 'MODULE_NOT_ADMITTED',
             'executor_task': 'executor', 'sha': self.old, 'modules': []}]
        d6 = {'result_head': head, 'recorded_result_head': head, 'dirty': False}
        pr = {'number': 17, 'head': {'sha': head}, 'state': 'open', 'merged': False}
        with patch.object(advance.selfdev_test_backend, 'read_setting',
                          return_value={'backend': 'ssh'}):
            self.assertEqual(advance.decide(record, d6, pr, {}), 'RUN_REMOTE_TEST')
            self.assertEqual(advance.decide(record, d6, pr, {}, docs_only=True),
                             'DISPATCH_REVIEW')

    def assert_stopped(self):
        before = self.git('status', '--porcelain')
        self.assertEqual(self.step()['codes'], ['MERGE_PR_CONFLICT'])
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.old)
        self.assertEqual(self.git('status', '--porcelain'), before)
        self.assertEqual(self.remote(), self.old)
        self.assertFalse(self.recorded)

    def test_other_conflict_alone(self):
        self.branches(other=True, digest=False)
        self.assert_stopped()

    def test_other_conflict_with_digest(self):
        self.branches(other=True)
        self.assert_stopped()

    def test_dirty_d6(self):
        self.branches()
        (self.root / 'AGENTS.md').write_bytes(b'pending edit\n')
        self.assertEqual(self.step()['codes'], ['PUBLISH_D6_MISMATCH'])
        self.assertEqual((self.root / 'AGENTS.md').read_bytes(), b'pending edit\n')
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.old)
        self.assertEqual(self.remote(), self.old)
        self.assertFalse(self.recorded)
