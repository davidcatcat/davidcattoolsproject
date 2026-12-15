"""#2793: the result collectors accept a project worktree record.

A made-up local project repository with no llmtool file in it stands in for a
registered project; its worktree record has the shape the D6 lifecycle
script writes for ``--project`` (C-1). No environment step, report or virtual
environment exists, and the ENV-2 validator must not be asked.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from llmtool import task_completion
from llmtool import task_completion_part2
from llmtool.errors import LLMToolError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import d6_worktree_lifecycle as lifecycle  # noqa: E402

TASK = 'project-task'
BRANCH = 'test/project-task'
AGENT = 'codex-developer-test'
SESSION = 'live test session'
BINDING = {'task_id': '1' * 32, 'run_id': '2' * 32, 'contract_digest': '3' * 64}
WRITE = ['README.md']
INVALID = 'D6_PROJECT_RECORD_INVALID'


def _git(cwd, *args):
    return subprocess.run(['/usr/bin/git', *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class ProjectWorktreeResultTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(os.path.realpath(temp.name))
        self.repo = base / 'alpha'
        self.repo.mkdir(mode=0o700)
        _git(self.repo, 'init', '-q', '-b', 'main')
        _git(self.repo, 'config', 'user.name', 'D6 test')
        _git(self.repo, 'config', 'user.email', 'd6@example.invalid')
        (self.repo / 'README.md').write_text('project\n', encoding='utf-8')
        _git(self.repo, 'add', 'README.md')
        _git(self.repo, 'commit', '-q', '-m', 'base')
        self.base_sha = _git(self.repo, 'rev-parse', 'HEAD')
        self.root = base / 'alpha-work' / 'tasks' / TASK
        self.root.parent.mkdir(parents=True, mode=0o700)
        _git(self.repo, 'worktree', 'add', '-q', '-b', BRANCH, str(self.root), self.base_sha)
        self.root.chmod(0o700)
        self.common = str(self.repo / '.git')
        (self.repo / '.git' / 'llmtool-worktrees').mkdir(mode=0o700)
        self.record_path = self.repo / '.git' / 'llmtool-worktrees' / (TASK + '.json')
        github = patch.object(task_completion, '_github_get',
                              side_effect=AssertionError('no GitHub read expected'))
        github.start()
        self.addCleanup(github.stop)

    def write_record(self, head, *, drop=(), **changes):
        """Write the record as d6_worktree_lifecycle.py --project leaves it."""
        info = self.root.stat()
        record = {
            'schema_version': 1, 'task_id': TASK, 'trusted_agent_id': AGENT,
            'session_ref': SESSION, 'root_realpath': str(self.root),
            'physical_identity': {'device': info.st_dev, 'inode': info.st_ino,
                                  'uid': info.st_uid, 'mode': '0o700'},
            'git_common_dir': self.common, 'branch': BRANCH, 'base_sha': self.base_sha,
            'head_sha': head, 'state': 'ACTIVE', 'lock_state': 'LOCKED',
            'evidence_refs': ['Created by d6_worktree_lifecycle.py for project alpha; '
                              'no llmtool environment step'],
            'retention_paths': [], 'disposition': 'ACTIVE_TASK',
            'project_id': 'alpha',
            lifecycle.PROJECT_ENVIRONMENT_FIELD: lifecycle.PROJECT_NO_ENVIRONMENT,
        }
        for key in drop:
            record.pop(key)
        record.update(changes)
        self.record_path.write_text(json.dumps(record), encoding='utf-8')
        self.record_path.chmod(0o600)

    def change(self):
        (self.root / 'README.md').write_text('project changed\n', encoding='utf-8')

    def commit(self):
        self.change()
        _git(self.root, 'add', 'README.md')
        _git(self.root, 'commit', '-q', '-m', 'developer result')
        return _git(self.root, 'rev-parse', 'HEAD')

    def committed(self, head, collector='executor', **overrides):
        artifact = subprocess.check_output(
            ['/usr/bin/git', 'diff', '--binary', self.base_sha, head],
            cwd=self.root, text=True)
        kwargs = dict(task_id=TASK, expected_common_dir=self.common,
                      expected_root=str(self.root), expected_branch=BRANCH,
                      source_sha=self.base_sha, task_binding=dict(BINDING),
                      expected_agent=AGENT, expected_session_ref=SESSION,
                      expected_native_session_id=None, write_paths=list(WRITE))
        if collector == 'claude':
            kwargs['claude_result'] = {'executor_task_id': TASK, 'head_sha': head}
            kwargs.update(overrides)
            return task_completion.collect_claude_result(**kwargs)
        kwargs.update(artifact=artifact,
                      artifact_sha256=hashlib.sha256(artifact.encode()).hexdigest())
        kwargs.update(overrides)
        return task_completion.collect_executor_result(**kwargs)

    def uncommitted(self, **overrides):
        artifact = subprocess.check_output(
            ['/usr/bin/git', 'diff', '--binary', '--no-ext-diff', '--no-textconv',
             '--no-renames', self.base_sha, '--'], cwd=self.root)
        kwargs = dict(task_id=TASK, expected_common_dir=self.common,
                      expected_root=str(self.root), expected_branch=BRANCH,
                      source_sha=self.base_sha, task_binding=dict(BINDING),
                      expected_agent=AGENT, expected_session_ref=SESSION,
                      expected_native_session_id=None, write_paths=list(WRITE),
                      read_paths=list(WRITE), artifact=artifact.decode('utf-8'),
                      artifact_sha256=hashlib.sha256(artifact).hexdigest())
        kwargs.update(overrides)
        return task_completion.collect_executor_worktree_result(**kwargs)

    def code(self, call):
        with self.assertRaises(LLMToolError) as raised:
            call()
        return raised.exception.completion_code

    def tree_files(self):
        return sorted(str(path.relative_to(self.root)) for path in self.root.rglob('*')
                      if '.git' not in path.relative_to(self.root).parts)

    def test_project_record_passes_environment_check_and_other_checks_still_apply(self):
        self.assertEqual(task_completion_part2.PROJECT_NO_ENVIRONMENT,
                         lifecycle.PROJECT_NO_ENVIRONMENT)
        # Uncommitted result (the direct result event's collector).
        self.change()
        self.write_record(self.base_sha)
        with patch.object(task_completion, 'validate_env2_pass_marker',
                          wraps=task_completion.validate_env2_pass_marker) as env2:
            result = self.uncommitted()
        env2.assert_not_called()
        self.assertEqual(self.tree_files(), ['README.md'])
        self.assertEqual((result['result_mode'], result['changed_paths'], result['task_id']),
                         ('UNCOMMITTED_WORKTREE', ['README.md'], BINDING['task_id']))
        for label, overrides, expected in (
                ('wrong head', {'expected_result_head': 'f' * 40}, 'D6_TASK_BINDING_MISMATCH'),
                ('other agent', {'expected_agent': 'other-agent'}, 'D6_TASK_BINDING_MISMATCH'),
                ('outside write scope', {'write_paths': ['other.txt'],
                                         'read_paths': ['other.txt']},
                 'WORKTREE_SCOPE_MISMATCH')):
            with self.subTest(collector='uncommitted', refusal=label):
                self.assertEqual(self.code(lambda: self.uncommitted(**overrides)), expected)

        # Committed result (task complete's collectors).
        head = self.commit()
        self.write_record(head)
        with patch.object(task_completion, 'validate_env2_pass_marker',
                          wraps=task_completion.validate_env2_pass_marker) as env2:
            for collector in ('executor', 'claude'):
                with self.subTest(collector=collector):
                    result = self.committed(head, collector)
                    self.assertEqual((result['result_head'], result['changed_paths'],
                                      result['executor_task_id']),
                                     (head, ['README.md'], TASK))
        env2.assert_not_called()
        self.assertEqual(self.tree_files(), ['README.md'])
        for label, overrides, expected in (
                ('other agent', {'expected_agent': 'other-agent'}, 'D6_TASK_BINDING_MISMATCH'),
                ('outside write scope', {'write_paths': ['other.txt']},
                 'RESULT_SCOPE_MISMATCH')):
            with self.subTest(collector='executor', refusal=label):
                self.assertEqual(self.code(lambda: self.committed(head, **overrides)), expected)
        # Wrong head: the record still names the base, the tree moved on.
        self.write_record(self.base_sha)
        with self.subTest(collector='executor', refusal='wrong head'):
            self.assertEqual(self.code(lambda: self.committed(head)), 'RESULT_HEAD_MISMATCH')

    def test_partial_or_mixed_records_refuse_and_llmtool_record_needs_marker(self):
        marker = {'schema_version': 1, 'result': 'PASS'}
        field = lifecycle.PROJECT_ENVIRONMENT_FIELD
        cases = (
            ('no-environment value without a project', {'drop': ('project_id',)}, INVALID),
            ('project with another value', {field: 'PASS'}, INVALID),
            ('project without the value', {'drop': (field,)}, INVALID),
            ('empty project', {'project_id': ''}, INVALID),
            ('project record with a pass marker', {'env2_pass_marker': marker}, INVALID),
            ('no-environment value alone with a pass marker',
             {'drop': ('project_id',), 'env2_pass_marker': marker}, INVALID),
            ('project with another value and a pass marker',
             {field: 'PASS', 'env2_pass_marker': marker}, INVALID),
            ('project record with an approved tooling value',
             {'env2_approved_tooling_sha': None}, INVALID),
            ('llmtool record without a pass marker',
             {'drop': ('project_id', field)}, 'D6_ENV2_PASS_MARKER_MISSING'),
        )

        def record(head, changes):
            changes = dict(changes)
            drop = changes.pop('drop', ())
            if 'env2_approved_tooling_sha' in changes:
                changes['env2_approved_tooling_sha'] = head
            self.write_record(head, drop=drop, **changes)

        self.change()
        for label, changes, expected in cases:
            with self.subTest(collector='uncommitted', record=label):
                record(self.base_sha, changes)
                self.assertEqual(self.code(self.uncommitted), expected)
        head = self.commit()
        for collector in ('executor', 'claude'):
            for label, changes, expected in cases:
                with self.subTest(collector=collector, record=label):
                    record(head, changes)
                    self.assertEqual(self.code(lambda: self.committed(head, collector)),
                                     expected)


if __name__ == '__main__':
    unittest.main()
