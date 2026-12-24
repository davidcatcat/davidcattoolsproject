"""#2793: implicit Reviewer choice for a project considers only allowed providers.

The project setting, dispatch policy and quota are fixed stand-ins. No provider
runs, no file is read and no credential-shaped string appears here.
"""

import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import (review_dispatch, single_ai_mode, trust,
                     worker_availability)
from llmtool.errors import LLMToolError

ALLOWED = SimpleNamespace(allowed=True, reason_code='OWNER_POLICY_ALLOWED')
PAUSED = SimpleNamespace(allowed=False, reason_code='OWNER_PAUSED')
NOT_ALLOWED = 'PROJECT_PROVIDER_NOT_ALLOWED'
UNDECLARED = 'PROJECT_PROVIDER_UNDECLARED'
CLAUDE, CODEX = 'claude-reviewer', 'codex-reviewer'


class ProjectReviewerChoiceTests(unittest.TestCase):
    def setUp(self):
        self.config = SimpleNamespace(
            project_id='sample', data_class='INTERNAL',
            allowed_providers=('claude', 'opencode'))
        self.policy_allowed = {CLAUDE, CODEX}
        self.quota = set()
        self.task = {
            'task_id': 'c' * 32,
            'project_id': 'sample',
            'developer': {'provider_profile': 'opencode'},
        }
        self.load_trust = mock.patch.object(
            trust, 'load_trust', side_effect=lambda: self.config).start()
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(
            review_dispatch, '_policy',
            side_effect=lambda _task, key: (ALLOWED if key in self.policy_allowed
                                            else PAUSED)).start()
        mock.patch.object(review_dispatch.reviewer_setting, 'reviewers',
                          return_value=None).start()
        mock.patch.object(worker_availability, 'fresh_quota_fail',
                          side_effect=lambda _store, key: key in self.quota).start()

    def select(self, requested=None, kind='formal', task=None):
        return review_dispatch._select_reviewer(
            self.task if task is None else task, requested, store=object(), kind=kind)

    def refused(self, code, **kwargs):
        with self.assertRaises(LLMToolError) as caught:
            self.select(**kwargs)
        self.assertEqual(caught.exception.review_dispatch_code, code)

    def test_opencode_project_chooses_its_allowed_reviewer_formal_and_security(self):
        for kind in ('formal', 'security'):
            with self.subTest(kind=kind, allowed=('claude', 'opencode')):
                self.config.allowed_providers = ('claude', 'opencode')
                self.assertEqual(self.select(kind=kind), CLAUDE)
            with self.subTest(kind=kind, allowed=('codex', 'opencode')):
                self.config.allowed_providers = ('codex', 'opencode')
                self.assertEqual(self.select(kind=kind), CODEX)

    def test_project_with_no_usable_reviewer_refuses_before_selection(self):
        for kind in ('formal', 'security'):
            with self.subTest(kind=kind, code=NOT_ALLOWED):
                self.config.allowed_providers = ('opencode',)
                self.refused(NOT_ALLOWED, kind=kind)
            with self.subTest(kind=kind, code=UNDECLARED):
                self.config.data_class = None
                self.refused(UNDECLARED, kind=kind)
                self.config.data_class = 'INTERNAL'

    def test_allowed_reviewer_held_by_quota_or_policy_keeps_its_code(self):
        for kind in ('formal', 'security'):
            with self.subTest(kind=kind, hold='quota'):
                self.config.allowed_providers = ('claude',)
                self.quota = {CLAUDE}
                self.refused(worker_availability.REFUSAL_CODE, kind=kind)
            with self.subTest(kind=kind, hold='policy'):
                self.quota = set()
                self.policy_allowed = {CODEX}
                self.refused('REVIEWER_NOT_ALLOWED', kind=kind)
                self.policy_allowed = {CLAUDE, CODEX}

    def test_named_reviewer_is_not_replaced_and_is_refused_by_the_project_check(self):
        self.config.allowed_providers = ('claude', 'opencode')
        self.assertEqual(self.select(CODEX), CODEX)
        with self.assertRaises(LLMToolError) as caught:
            review_dispatch._refuse_unless_project_allows('sample', self.config, CODEX)
        self.assertEqual(caught.exception.review_dispatch_code, NOT_ALLOWED)

    def test_own_repository_reads_no_project_setting(self):
        task = {'task_id': 'c' * 32,
                'developer': {'provider_profile': 'opencode'}}
        self.load_trust.side_effect = AssertionError('trust was read')
        self.assertEqual(self.select(kind='formal', task=task), CODEX)
        self.assertEqual(self.select(kind='security', task=task), CODEX)

    def test_own_family_review_is_not_loosened_by_the_project_list(self):
        task = {'task_id': 'c' * 32, 'project_id': 'sample',
                'developer': {'provider_profile': 'claude'}}
        self.config.allowed_providers = ('claude',)
        with mock.patch.object(single_ai_mode, 'enabled', return_value=True):
            self.refused(NOT_ALLOWED, task=task)

    def test_same_family_only_setting_uses_same_family_code_not_project_code(self):
        task = {'task_id': 'c' * 32, 'project_id': 'sample',
                'developer': {'provider_profile': 'claude'}}
        self.config.allowed_providers = ('claude', 'opencode')
        with mock.patch.object(single_ai_mode, 'enabled', return_value=False), \
                mock.patch.object(review_dispatch.reviewer_setting, 'reviewers',
                                  return_value=(CLAUDE,)):
            self.refused('REVIEWER_SAME_FAMILY', kind='formal', task=task)
            self.refused('SECURITY_REVIEWER_SAME_FAMILY', kind='security', task=task)

    def test_default_order_with_agy_alone_refuses_without_project_code(self):
        self.config.data_class = None
        with mock.patch.object(review_dispatch.repair_policy,
                               'formal_reviewer_order',
                               return_value=['agy-reviewer']):
            self.refused('REVIEWER_NOT_ALLOWED', kind='formal')


if __name__ == '__main__':
    unittest.main()
