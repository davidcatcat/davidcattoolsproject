"""#2793: the project provider decision is asked at review, arbiter and AI Debug dispatch.

The project settings here are stand-ins built in the test; the fixtures of the
existing project worktree tests supply every other seam. No provider runs.
"""

import os
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_project_debug_worktree_and_task_end_2793 as debug_fixture
import test_project_reviewer_worktree_2793 as review_fixture

from llmtool import high_debug, project_provider_allowance, review_dispatch, trust
from llmtool.errors import LLMToolError

UNDECLARED = 'PROJECT_PROVIDER_UNDECLARED'
NOT_ALLOWED = 'PROJECT_PROVIDER_NOT_ALLOWED'


def setUpModule():
    review_fixture.setUpModule()


def tearDownModule():
    review_fixture.tearDownModule()


def _setting(providers):
    """A selected project's setting; providers None means nothing was declared."""
    return SimpleNamespace(
        project_id='alpha', canonical_root='/repo', tasks_root='/tasks', sha256='a' * 64,
        data_class=None if providers is None else 'INTERNAL',
        allowed_providers=providers)


# Each fixture route is codex; the refusing settings leave codex out.
REFUSING = ((_setting(None), UNDECLARED), (_setting(('claude', 'agy')), NOT_ALLOWED))


class ReviewProviderTests(unittest.TestCase):
    setUp = review_fixture.ProjectReviewerWorktreeTests.setUp
    read_registration = review_fixture.ProjectReviewerWorktreeTests.read_registration
    run_reviewer = review_fixture.ProjectReviewerWorktreeTests.run_reviewer
    invoke = review_fixture.ProjectReviewerWorktreeTests.invoke

    def test_refused_before_claim_worktree_and_prompt(self):
        for kind in review_fixture.KINDS:
            for setting, code in REFUSING:
                with self.subTest(kind=kind, code=code):
                    self.setUp()
                    self.load_trust.return_value = setting
                    before = dict(self.store.data)
                    with self.assertRaises(LLMToolError) as caught:
                        self.invoke(kind)
                    self.assertEqual(caught.exception.review_dispatch_code, code)
                    self.assertEqual(self.store.data, before)
                    review_dispatch._review_rules.assert_not_called()
                    self.lifecycle.assert_not_called()
                    self.runner.assert_not_called()

    def test_allowed_provider_goes_on(self):
        for kind in review_fixture.KINDS:
            with self.subTest(kind=kind):
                self.setUp()
                self.load_trust.return_value = _setting(('codex',))
                self.invoke(kind)
                claim = self.store.data['review_dispatch_claim'][-1]
                self.assertEqual(claim['state'], 'COMPLETED')
                self.assertEqual(len(self.lifecycle.call_args_list), 2)
                self.runner.assert_called_once()

    def test_own_repository_is_not_judged(self):
        os.environ.pop(trust.PROJECT_ENV)
        del self.store.data['project_id']
        del self.executor.project_id, self.executor.llmtool_environment
        decide = Mock()
        with patch.object(project_provider_allowance, 'config_provider_allowance', decide):
            self.invoke('formal')
        decide.assert_not_called()
        self.load_trust.assert_not_called()
        self.assertEqual(self.store.data['review_dispatch_claim'][-1]['state'], 'COMPLETED')
        create, bind = self.lifecycle.call_args_list
        self.assertNotIn('--project', create.args[0])
        self.assertNotIn('--project', bind.args[0])

    def test_refusal_leaves_an_existing_claim_untouched(self):
        for state in ('CLAIMED', 'COMPLETED'):
            with self.subTest(state=state):
                self.setUp()
                self.kind = 'formal'
                self.load_trust.return_value = _setting(None)
                prior = {'executor_task': review_fixture.EXECUTOR, 'pr': review_fixture.PR,
                         'head_sha': review_fixture.HEAD, 'version': 1, 'state': state,
                         'reviewer_task': 'reviewer-old', 'native_session_id': None,
                         'account_mode': 'ROLES', 'review_kind': 'formal',
                         'claimed_at': '2026-12-01T00:00:00Z',
                         'updated_at': '2026-12-01T00:00:00Z'}
                if state == 'COMPLETED':
                    prior['review_result'] = {
                        'task_id': review_fixture.TASK, 'run_id': 'e' * 32,
                        'contract_digest': 'd' * 64, 'head': review_fixture.HEAD,
                        'verdict': 'PASS', 'review_text': 'Plain review text for the test.'}
                self.store.data['review_dispatch_claim'] = [prior]
                before = dict(self.store.data)
                lister, poster = Mock(return_value=[]), Mock()
                with self.assertRaises(LLMToolError) as caught:
                    review_dispatch.dispatch_review(
                        store=self.store, task_id=review_fixture.TASK,
                        executor_task=review_fixture.EXECUTOR, pr_number=review_fixture.PR,
                        version=1, kind='formal',
                        prompt_renderer=lambda *_: 'Rendered prompt.\n',
                        codex_runner=self.runner, comment_lister=lister,
                        comment_poster=poster)
                self.assertEqual(caught.exception.review_dispatch_code, UNDECLARED)
                self.assertEqual(self.store.data, before)
                self.assertEqual(self.store.data['review_dispatch_claim'][0]['state'], state)
                lister.assert_not_called()
                poster.assert_not_called()
                self.lifecycle.assert_not_called()
                self.runner.assert_not_called()


class DebugProviderTests(unittest.TestCase):
    setUp = debug_fixture.ProjectDebugTests.setUp
    create = staticmethod(debug_fixture.ProjectDebugTests.create)
    run_provider = staticmethod(debug_fixture.ProjectDebugTests.run_provider)
    invoke = debug_fixture.ProjectDebugTests.invoke

    def test_refused_before_reservation_worktree_and_run(self):
        for setting, code in REFUSING:
            with self.subTest(code=code):
                self.setUp()
                trust.load_trust.return_value = setting
                with self.assertRaises(LLMToolError) as caught:
                    self.invoke()
                self.assertEqual(caught.exception.high_debug_code, code)
                self.assertEqual(self.store.entries, [])
                self.snapshot.assert_not_called()
                self.lifecycle.assert_not_called()
                self.runner.assert_not_called()

    def test_allowed_provider_goes_on(self):
        trust.load_trust.return_value = _setting(('codex',))
        self.invoke()
        self.runner.assert_called_once()
        self.lifecycle.assert_called_once()
        self.assertEqual(self.store.entries[0]['status'], 'RCA_CONFIRMED')

    def test_refusal_does_not_reroute_to_claude_debug(self):
        trust.load_trust.return_value = _setting(('claude',))
        with patch.object(high_debug, 'run_high_debug',
                          wraps=high_debug.run_high_debug) as run:
            with self.assertRaises(LLMToolError) as caught:
                high_debug.run_high_debug_with_fallback(
                    store=self.store, task_id=debug_fixture.TASK, executor_task='executor',
                    pr_number=debug_fixture.PR, family=debug_fixture.FAMILY,
                    failed_corrections=2, runner=self.runner,
                    read_registration=Mock(return_value=self.registration))
        self.assertEqual(caught.exception.high_debug_code, NOT_ALLOWED)
        self.assertEqual([item.kwargs['route'] for item in run.call_args_list], ['codex'])
        self.assertEqual(self.store.entries, [])
        self.lifecycle.assert_not_called()
        self.runner.assert_not_called()

    def test_own_repository_is_not_judged(self):
        os.environ.pop(trust.PROJECT_ENV)
        self.registration.project_id = None
        self.registration.llmtool_environment = None
        # The own-repository path also asks the clean status after the run.
        self.lifecycle.side_effect = lambda argv, **kwargs: (
            self.create(argv) if '--task-id' in argv
            else subprocess.CompletedProcess(argv, 0, stdout=b'', stderr=b''))
        decide = Mock()
        with patch.object(project_provider_allowance, 'config_provider_allowance', decide):
            self.invoke()
        decide.assert_not_called()
        self.runner.assert_called_once()
        self.assertNotIn('--project', self.lifecycle.call_args_list[0].args[0])
        self.assertEqual(self.store.entries[0]['status'], 'RCA_CONFIRMED')


if __name__ == '__main__':
    unittest.main()
