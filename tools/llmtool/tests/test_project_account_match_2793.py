"""#2793: a project's trust login must match the machine's AI GitHub account."""

import contextlib
import hashlib
import json
import os
import tempfile
import types
import unittest
from unittest import mock

from llmtool import github_identity, project_files_read, task_advance, trust
from llmtool.trust import PROJECT_ENV


KEY = 'sample'
SLUG = 'example/sample'
ORIGIN = 'https://github.com/example/sample.git'
AI_LOGIN = 'sample-ai'
OTHER_LOGIN = 'other-ai'
MESSAGES = 'The project is registered for another GitHub account.'


def _identity(login):
    return {'github_identity': {'login': login, 'user_id': 1}}


class ProjectAccountMatchTests(unittest.TestCase):
    def load(self, document, *, key=KEY, slug=SLUG, ai=AI_LOGIN, ai_error=None):
        raw = json.dumps(document).encode('utf-8')
        digest = hashlib.sha256(raw).hexdigest()
        config = types.SimpleNamespace(
            project_id=key, sha256=digest,
            repository={'slug': slug, 'allowed_origins': [ORIGIN]},
            canonical_root=tempfile.gettempdir())
        source = project_files_read.ProjectTrustRead(raw, digest)
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, {PROJECT_ENV: key}))
            stack.enter_context(mock.patch.object(trust, 'load_trust', return_value=config))
            stack.enter_context(mock.patch.object(
                project_files_read, 'read_project_trust', return_value=source))
            if ai_error is None:
                stack.enter_context(mock.patch.object(
                    github_identity, 'ai_login', return_value=ai))
            else:
                stack.enter_context(mock.patch.object(
                    github_identity, 'ai_login', side_effect=ai_error))
            return task_advance._load_project(key)

    def assertRefused(self, code, document, **kwargs):
        with self.assertRaises(task_advance._ProjectModeRefused) as refused:
            self.load(document, **kwargs)
        self.assertEqual(refused.exception.code, code)

    def test_same_account_loads(self):
        project = self.load(dict(_identity(AI_LOGIN), target_branch='main'))
        self.assertEqual(project.key, KEY)

    def test_same_account_in_other_case_loads(self):
        for login in (AI_LOGIN.upper(), 'Sample-Ai'):
            with self.subTest(login=login):
                project = self.load(dict(_identity(login), target_branch='main'))
                self.assertEqual(project.key, KEY)

    def test_another_account_refuses_with_mismatch(self):
        self.assertRefused(task_advance.PROJECT_GITHUB_IDENTITY_MISMATCH,
                           dict(_identity(OTHER_LOGIN), target_branch='main'))

    def test_unreadable_ai_account_refuses_unverified(self):
        error = github_identity.GitHubIdentityError('OWNER_ANCHORS_MISSING')
        self.assertRefused(task_advance.PROJECT_IDENTITY_UNVERIFIED,
                           dict(_identity(AI_LOGIN), target_branch='main'),
                           ai_error=error)
        for document in ({'target_branch': 'main'}, _identity(None),
                         {'github_identity': {}, 'target_branch': 'main'},
                         {'github_identity': 'sample-ai', 'target_branch': 'main'}):
            with self.subTest(document=document):
                self.assertRefused(task_advance.PROJECT_IDENTITY_UNVERIFIED, document)

    def test_two_projects_with_same_account_both_load(self):
        document = dict(_identity(AI_LOGIN), target_branch='main')
        first = self.load(document, key='first', slug='example/first')
        second = self.load(document, key='second', slug='example/second')
        self.assertEqual((first.key, second.key), ('first', 'second'))

    def test_mismatch_answer_shows_code_and_names_no_account(self):
        result = task_advance._advance_refused(
            'task-1', task_advance.PROJECT_GITHUB_IDENTITY_MISMATCH)
        self.assertEqual(result['codes'], ['PROJECT_GITHUB_IDENTITY_MISMATCH'])
        message = result['result']['message']
        self.assertEqual(message, MESSAGES)
        self.assertEqual(message.count('.'), 1)
        self.assertNotIn(AI_LOGIN, message)
        self.assertNotIn(OTHER_LOGIN, message)


if __name__ == '__main__':
    unittest.main()
