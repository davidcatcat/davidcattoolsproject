"""#2793: project-mode publish needs the registered ``worktree_write`` permission.

Publish in project mode adds and commits the Developer's result in the
project's worktree. It now refuses first, with the policy gate's own code,
unless the permission declared in the project's registered trust is exactly
``True``. The fixture is the one of test_project_publish_advance_2793 (a
throwaway project repository built with the real ``/usr/bin/git``), with the
same stand-ins; no test uses the network or any credential.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import types
import unittest
from unittest import mock

from llmtool import project_files_read, project_policy_gate, task_advance, trust
from llmtool.trust import PROJECT_ENV, TrustError

import test_project_publish_advance_2793 as base


def _gate_code(permissions):
    """The code the policy gate itself refuses these permissions with."""
    try:
        project_policy_gate.require_operation_permission(permissions, 'worktree_write')
    except TrustError as exc:
        return exc.code
    raise AssertionError('the gate allowed')


def _permissions(worktree_write):
    return dict(base.WORKTREE_WRITE, worktree_write=worktree_write)


class PublishPermissionTests(base._Base):
    def with_permissions(self, permissions):
        self.project = task_advance.ProjectMode(
            base.KEY, base.SLUG, (base.ORIGIN,), str(self.fx.repo), 'main', permissions)

    def worktree_state(self):
        return (self.fx.read('rev-parse', 'HEAD'), self.fx.read('ls-files', '--stage'),
                self.fx.read('ls-files', '--others', '--exclude-standard'),
                self.fx.read('log', '--format=%H', 'task'),
                (self.fx.worktree / 'notes.txt').read_text(encoding='utf-8'))

    def test_not_exactly_true_refuses_before_any_add_or_commit(self):
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        missing = dict(base.WORKTREE_WRITE)
        del missing['worktree_write']
        cases = (('false', _permissions(False)), ('missing', missing),
                 ('one', _permissions(1)), ('text', _permissions('true')),
                 ('no permissions', None))
        for label, permissions in cases:
            with self.subTest(label):
                self.processes.clear()
                self.network_calls.clear()
                self.with_permissions(permissions)
                # A Task that claims the permission does not grant it.
                record = self.task()
                record['permissions'] = {'worktree_write': True}
                record_before = copy.deepcopy(record)
                before = self.worktree_state()
                result = self.advance(record)
                self.assertEqual(result['codes'], [_gate_code(permissions)])
                self.assertEqual(result['codes'], ['PROJECT_PERMISSION_DENIED'])
                self.assertFalse({'add', 'commit'} & set(self.subcommands()))
                # The publish step made no Git or network call at all; the
                # status read project mode already makes before it stays.
                self.assertIn('status', self.subcommands())
                self.assertEqual(self.network_calls, [])
                self.assertEqual(self.worktree_state(), before)
                self.assertEqual(record, record_before)
                self.assertEqual(self.recorded, [])
                self.assertEqual(self.fx.registered_head(), self.fx.start)
                self.assert_nothing_unprotected()

    def test_exactly_true_commits_even_without_push_permission(self):
        self.with_permissions(_permissions(True))
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        result = self.advance(self.task())
        self.assertEqual(result['codes'], ['PROJECT_PERMISSION_DENIED'])
        head = self.fx.read('rev-parse', 'HEAD')
        self.assertEqual(result['head'], head)
        self.assertEqual(self.fx.read('rev-parse', 'HEAD^'), self.fx.start)
        self.assertEqual(self.subcommands().count('add'), 1)
        self.assertEqual(self.subcommands().count('commit'), 1)
        self.assertEqual(len(self.recorded), 1)
        self.assertEqual(self.fx.registered_head(), head)
        self.assert_nothing_unprotected()


class RegisteredTrustTests(unittest.TestCase):
    """_load_project takes the permissions from the digest-checked trust bytes."""

    def load(self, document, *, digest_matches=True):
        document = {'github_identity': {'login': 'fixture-ai', 'user_id': 1}, **document}
        raw = json.dumps(document).encode('utf-8')
        digest = hashlib.sha256(raw).hexdigest()
        config = types.SimpleNamespace(
            project_id=base.KEY, sha256=digest if digest_matches else 'other-digest',
            repository={'slug': base.SLUG, 'allowed_origins': [base.ORIGIN]},
            canonical_root=tempfile.gettempdir())
        with mock.patch.dict(os.environ, {PROJECT_ENV: base.KEY}), \
                mock.patch.object(trust, 'load_trust', return_value=config), \
                mock.patch.object(task_advance.github_identity, 'ai_login',
                                  return_value='fixture-ai'), \
                mock.patch.object(project_files_read, 'read_project_trust',
                                  return_value=project_files_read.ProjectTrustRead(raw, digest)):
            return task_advance._load_project(base.KEY)

    def test_permissions_come_from_the_registered_trust_bytes(self):
        for value in (True, False):
            with self.subTest(worktree_write=value):
                project = self.load({'target_branch': 'main',
                                     'permissions': _permissions(value)})
                self.assertEqual(project.permissions, _permissions(value))
                self.assertEqual(project.target_branch, 'main')
        # A trust document with no permissions gives none, which the gate refuses.
        project = self.load({'target_branch': 'main'})
        self.assertIsNone(project.permissions)
        self.assertEqual(_gate_code(project.permissions), 'PROJECT_PERMISSION_DENIED')

    def test_bytes_that_do_not_match_the_checked_digest_are_not_used(self):
        with self.assertRaises(task_advance._ProjectModeRefused) as refused:
            self.load({'target_branch': 'main', 'permissions': _permissions(True)},
                      digest_matches=False)
        self.assertEqual(refused.exception.code, task_advance.PROJECT_SELECTION_UNAVAILABLE)


if __name__ == '__main__':
    unittest.main()
