"""#2793 project mode carries only checks from digest-matched trust bytes."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import project_checks, project_files_read, task_advance, trust
from test_project_checks import _synthetic_ci_trust


LOCAL = {'name': 'unit', 'mode': 'local', 'command': ['make', 'test']}
REMOTE = {'name': 'device', 'mode': 'remote', 'command': ['make', 'device-test']}
GITHUB = {'name': 'ci', 'mode': 'github', 'github_check': 'synthetic-code-check'}


class DeclaredChecksTests(unittest.TestCase):
    def load(self, document, *, mismatch=False):
        raw = json.dumps(dict(
            {'github_identity': {'login': 'fixture-ai', 'user_id': 1}},
            **document, target_branch='main')).encode()
        digest = hashlib.sha256(raw).hexdigest()
        source = project_files_read.ProjectTrustRead(raw, digest)
        with tempfile.TemporaryDirectory() as root:
            config = SimpleNamespace(
                project_id='sample', sha256='different' if mismatch else digest,
                repository={'slug': 'example/sample', 'allowed_origins': []},
                canonical_root=root)
            other = dict(LOCAL, command=['make', 'other'])
            Path(root, 'trust.json').write_text(json.dumps({'checks': [other]}),
                                                encoding='utf-8')
            record = {'project_id': 'sample', 'worktree': root, 'checks': [other],
                      'task_contract': {'test_commands': [{'argv': other['command']}]}}
            with mock.patch.dict(os.environ, {trust.PROJECT_ENV: 'sample'}), \
                    mock.patch.object(trust, 'load_trust', return_value=config), \
                    mock.patch.object(task_advance.github_identity, 'ai_login',
                                      return_value='fixture-ai'), \
                    mock.patch.object(project_files_read, 'read_project_trust',
                                      return_value=source) as read:
                project = task_advance._project_mode(record)
                read.assert_called_once_with(mock.ANY, 'sample')
                self.assertEqual(project.trust_digest, digest)
                return project

    def test_registered_checks_and_ci_trust_override_worktree_and_task(self):
        project = self.load({'checks': [LOCAL, GITHUB], 'ci_trust': _synthetic_ci_trust()})
        self.assertIsNone(project.checks_refusal)
        self.assertEqual(project.declared_checks, project_checks.ProjectChecksResult(
            project_checks.CONFIGURED, (
                project_checks.ProjectCheck('unit', 'local', command=('make', 'test')),
                project_checks.ProjectCheck('ci', 'github', github_check='synthetic-code-check'),
            )))

    def test_empty_is_not_tested(self):
        project = self.load({'checks': []})
        self.assertIsNone(project.checks_refusal)
        self.assertEqual(project.declared_checks,
                         project_checks.ProjectChecksResult(project_checks.NOT_TESTED, ()))

    def test_remote_mode_is_accepted_beside_local(self):
        project = self.load({'checks': [LOCAL, REMOTE]})
        self.assertIsNone(project.checks_refusal)
        self.assertEqual(project.declared_checks, project_checks.ProjectChecksResult(
            project_checks.CONFIGURED, (
                project_checks.ProjectCheck('unit', 'local', command=('make', 'test')),
                project_checks.ProjectCheck('device', 'remote',
                                            command=('make', 'device-test')),
            )))

    def test_refuse_whole_list_without_preventing_selection_or_using_fallbacks(self):
        for document in ({}, {'checks': {}}, {'checks': [LOCAL, LOCAL]},
                         {'checks': [GITHUB]}):
            with self.subTest(document=document):
                project = self.load(document)
                self.assertEqual(project.target_branch, 'main')
                self.assertIsNone(project.declared_checks)
                self.assertEqual(project.checks_refusal, 'PROJECT_DECLARED_CHECKS_REFUSED')

    def test_digest_mismatch_refuses_before_validation(self):
        with mock.patch.object(project_checks, 'validate_project_checks') as validate:
            with self.assertRaises(task_advance._ProjectModeRefused) as refused:
                self.load({'checks': [LOCAL]}, mismatch=True)
            self.assertEqual(refused.exception.code, task_advance.PROJECT_SELECTION_UNAVAILABLE)
            validate.assert_not_called()

    def test_own_mode_does_not_load_project(self):
        with mock.patch.dict(os.environ), mock.patch.object(task_advance, '_load_project') as load:
            os.environ.pop(trust.PROJECT_ENV, None)
            self.assertIsNone(task_advance._project_mode({}))
            load.assert_not_called()
