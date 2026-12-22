"""#2793: the project provider decision is asked at review, arbiter and AI Debug dispatch.

The project settings here are stand-ins built in the test; the fixtures of the
existing project worktree tests supply every other seam. No provider runs.
"""

import copy
import os
from pathlib import Path
import subprocess
import tempfile
from argparse import Namespace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_project_debug_worktree_and_task_end_2793 as debug_fixture
import test_project_reviewer_worktree_2793 as review_fixture

from llmtool import (developer_place_selection, high_debug, pm_caller,
                     project_provider_allowance, repair_policy, review_dispatch,
                     start_failure, task_completion, task_submission_cli as cli,
                     trust)
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore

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


class _ReadOnlyDeveloperStore:
    """TaskStore stand-in that serves one Task and fails the test on any write."""

    def __init__(self, record):
        self.record = copy.deepcopy(record)
        self.writes = 0

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise AssertionError('unexpected Task read')
        return copy.deepcopy(self.record)

    def _write(self, *_args, **_kwargs):
        self.writes += 1
        raise AssertionError('unexpected Task write')

    update = compare_and_update = d6_bind_compare_and_update = _write
    prepare_direct_dispatch = authorize_direct_spawn = record_opencode_launch = _write
    create = append_read_scope_advice = _write


class DeveloperProviderTests(unittest.TestCase):
    ROUTES = (
        ('claude', 'direct'),
        ('codex', 'direct'),
        ('codex', 'proposal'),
        ('opencode', 'proposal'),
        ('agy', 'direct'),
        ('gw-agent', 'direct'),
    )
    TASK_ID = '1' * 32
    RUN_ID = '2' * 32
    CONTRACT = '4' * 64
    EXECUTOR = 'executor-1'
    HEAD = 'a' * 40

    def setUp(self):
        env_patch = patch.dict(os.environ, {trust.PROJECT_ENV: 'alpha'})
        env_patch.start()
        self.addCleanup(env_patch.stop)

        def fail(name):
            return AssertionError(name + ' was called')

        self.load_trust = self._patch(trust, 'load_trust', return_value=_setting(('claude',)))
        self.git = self._patch(task_completion, '_git', side_effect=fail('Git'))
        self.popen = self._patch(subprocess, 'Popen', side_effect=fail('Popen'))
        self.run_proc = self._patch(subprocess, 'run', side_effect=fail('subprocess.run'))
        self.fork = self._patch(os, 'fork', side_effect=fail('os.fork'))
        self.repair_cap = self._patch(cli, '_check_delegate_repair_cap', return_value=None)
        self._patch(cli, '_refuse_project_remote_claude_at_delegate', return_value=None)
        self._patch(cli, '_refuse_project_remote_opencode_at_delegate', return_value=None)
        self._patch(cli, '_refuse_other_route_session_for_dispatch', return_value=None)
        self._patch(developer_place_selection, 'check_unpaired', return_value=None)
        self.delegates = {
            'claude': self._patch(cli, 'run_task_claude_delegate', return_value=0),
            'codex': self._patch(cli, 'run_task_codex_delegate', return_value=0),
            'opencode': self._patch(cli, 'run_task_opencode_delegate', return_value=0),
            'agy': self._patch(cli, 'run_task_agy_delegate', return_value=0),
            'gw-agent': self._patch(cli, 'run_task_gw_agent_delegate', return_value=0),
        }

    def _patch(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def _task(self, *, project=True, failed_profile=None, route='agy'):
        record = {
            'schema_version': 2, 'task_id': self.TASK_ID, 'run_id': self.RUN_ID,
            'state': 'PM_RESPONDED', 'response': 'PM response', 'request': 'request',
            'task_binding': {
                'task_id': self.TASK_ID,
                'run_id': self.RUN_ID,
                'contract_digest': self.CONTRACT,
            },
            'pm_assignment': {'route': failed_profile or route, 'risk': 'LOW',
                              'goal': 'goal', 'acceptance': ['a.txt is changed']},
            'developer': None, 'completion': None,
        }
        if project:
            record['project_id'] = 'alpha'
        if failed_profile is not None:
            record['developer'] = {
                'provider_profile': failed_profile, 'state': 'BLOCKED',
                'selection_source': 'PM', 'read_paths': ['a.txt'],
                'write_paths': ['a.txt'], 'acceptance': ['a.txt is changed'],
                'egress_basis': 'Bounded test fixture.', 'owner_assignment_ref': None,
                'timeout_seconds': 60,
            }
            record['completion'] = {
                'executor_task_id': self.EXECUTOR,
                'evidence': {'root': '/nonexistent/d6'},
            }
        return record

    def _args(self, route, mode, *, background=False):
        return Namespace(
            task_id=self.TASK_ID, provider=route, mode=mode, background=background,
            executor_task=self.EXECUTOR, cwd='/nonexistent/d6', selection_source='PM',
            acceptance=['a.txt is changed'], read_path=['a.txt'], write_path=['a.txt'],
            egress_basis='Bounded test fixture.', context_stdin=False,
            context='Bounded context.', repair_packet=None, reassign_from=None,
            timeout=None, data_class='SYNTHETIC' if route == 'gw-agent' else None)

    def _assert_nothing_started(self, store):
        self.git.assert_not_called()
        self.popen.assert_not_called()
        self.run_proc.assert_not_called()
        self.fork.assert_not_called()
        self.repair_cap.assert_not_called()
        for delegate in self.delegates.values():
            delegate.assert_not_called()
        self.assertEqual(store.writes, 0)

    def test_refused_before_git_program_or_write_for_each_route(self):
        all_providers = ('claude', 'codex', 'opencode', 'agy', 'gw-agent')
        for route, mode in self.ROUTES:
            others = tuple(p for p in all_providers if p != route)
            for setting, code in ((_setting(None), UNDECLARED),
                                  (_setting(others), NOT_ALLOWED)):
                with self.subTest(route=route, mode=mode, code=code):
                    self.load_trust.return_value = setting
                    store = _ReadOnlyDeveloperStore(self._task())
                    with self.assertRaises(LLMToolError) as caught:
                        cli.run_task_delegate(self._args(route, mode), store=store)
                    error = caught.exception
                    self.assertEqual(error.code, code)
                    self.assertEqual(error.completion_code, code)
                    self.assertIs(error.prelaunch_refusal, True)
                    self._assert_nothing_started(store)

    def _assert_route_reaches_own_start(self, route, mode, *, project=True):
        store = _ReadOnlyDeveloperStore(self._task(project=project, route=route))
        if route == 'codex' and mode == 'proposal':
            class _ReachedProposalStart(Exception):
                pass
            with patch.object(cli, '_delegate_d6_binding',
                              side_effect=_ReachedProposalStart) as d6_bind:
                with self.assertRaises(_ReachedProposalStart):
                    cli.run_task_delegate(self._args(route, mode), store=store)
            d6_bind.assert_called_once()
            return
        self.delegates[route].reset_mock()
        self.assertEqual(
            cli.run_task_delegate(self._args(route, mode), store=store), 0)
        self.delegates[route].assert_called_once()

    def test_allowed_route_goes_on_to_its_own_start(self):
        for route, mode in self.ROUTES:
            with self.subTest(route=route, mode=mode):
                self.load_trust.return_value = _setting((route,))
                self._assert_route_reaches_own_start(route, mode, project=True)

    def test_unreadable_project_selection_is_refused(self):
        self.load_trust.side_effect = trust.TrustError('TRUST_MISSING')
        store = _ReadOnlyDeveloperStore(self._task())
        with self.assertRaises(LLMToolError) as caught:
            cli.run_task_delegate(self._args('agy', 'direct'), store=store)
        error = caught.exception
        self.assertEqual(error.code, cli.PROJECT_SELECTION_UNAVAILABLE)
        self.assertEqual(error.completion_code, cli.PROJECT_SELECTION_UNAVAILABLE)
        self.assertIs(error.prelaunch_refusal, True)
        self._assert_nothing_started(store)

    def test_unreadable_project_selection_refused_with_real_task_store(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        tasks_dir = Path(temporary.name).resolve() / 'tasks'
        tasks_dir.mkdir(mode=0o700)
        real_store = TaskStore(tasks_dir)
        self.load_trust.side_effect = trust.TrustError('TRUST_MISSING')
        self._patch(pm_caller, 'check_caller',
                    side_effect=AssertionError('pm_caller.check_caller was called'))
        retry_args = Namespace(task_id=self.TASK_ID, executor_task=self.EXECUTOR,
                               pm_session='pm-session')
        entries = (
            ('run_task_delegate_checked',
             lambda: cli.run_task_delegate_checked(self._args('agy', 'direct'),
                                                   store=real_store)),
            ('run_task_delegate',
             lambda: cli.run_task_delegate(self._args('agy', 'direct'),
                                           store=real_store)),
            ('run_task_retry_start',
             lambda: cli.run_task_retry_start(retry_args, store=real_store)),
        )
        for name, call in entries:
            with self.subTest(entry=name):
                with self.assertRaises(LLMToolError) as caught:
                    call()
                error = caught.exception
                self.assertEqual(error.code, cli.PROJECT_SELECTION_UNAVAILABLE)
                self.assertEqual(error.completion_code, cli.PROJECT_SELECTION_UNAVAILABLE)
                self.assertIs(error.prelaunch_refusal, True)
                self.assertEqual(list(tasks_dir.iterdir()), [])
                self.git.assert_not_called()
                self.popen.assert_not_called()
                self.run_proc.assert_not_called()
                self.fork.assert_not_called()
                self.repair_cap.assert_not_called()
                for delegate in self.delegates.values():
                    delegate.assert_not_called()

    def test_own_repository_is_not_judged(self):
        os.environ.pop(trust.PROJECT_ENV)
        decide = Mock()
        with patch.object(project_provider_allowance, 'config_provider_allowance', decide):
            for route, mode in self.ROUTES:
                with self.subTest(route=route, mode=mode):
                    self._assert_route_reaches_own_start(route, mode, project=False)
        decide.assert_not_called()
        self.load_trust.assert_not_called()

    def test_auto_direct_replacement_judges_new_route(self):
        replaced = self._args('opencode', 'proposal')
        replaced.reassign_from = 'old-assignment'
        self._patch(cli, '_auto_direct_replacement', return_value=replaced)
        self.load_trust.return_value = _setting(('agy',))
        store = _ReadOnlyDeveloperStore(self._task())
        with self.assertRaises(LLMToolError) as caught:
            cli.run_task_delegate(self._args('agy', 'direct'), store=store)
        self.assertEqual(caught.exception.code, NOT_ALLOWED)
        self._assert_nothing_started(store)

        self.load_trust.return_value = _setting(('opencode',))
        self.assertEqual(
            cli.run_task_delegate(self._args('agy', 'direct'), store=store), 0)
        self.delegates['opencode'].assert_called_once()
        self.delegates['agy'].assert_not_called()

    def test_background_start_enforces_project_provider(self):
        bg_launch = self._patch(cli, '_run_background_delegate', return_value=0)
        self._patch(cli.worker_dispatch, 'evaluate',
                    return_value=SimpleNamespace(allowed=True, reason_code='OWNER_POLICY_ALLOWED'))
        for setting, code in ((_setting(None), UNDECLARED),
                              (_setting(('claude',)), NOT_ALLOWED)):
            with self.subTest(code=code):
                self.load_trust.return_value = setting
                store = _ReadOnlyDeveloperStore(self._task())
                with self.assertRaises(LLMToolError) as caught:
                    cli.run_task_delegate(
                        self._args('opencode', 'proposal', background=True), store=store)
                self.assertEqual(caught.exception.code, code)
                self.assertIs(caught.exception.prelaunch_refusal, True)
                bg_launch.assert_not_called()
                self._assert_nothing_started(store)

        self.load_trust.return_value = _setting(('opencode',))
        self._patch(cli, '_delegate_d6_binding', return_value=(
            SimpleNamespace(task_id=self.EXECUTOR, native_session_id=None,
                            project_id='alpha', llmtool_environment=None),
            SimpleNamespace(head=self.HEAD)))
        self._patch(cli, '_project_worktree', return_value=True)
        self._patch(cli, '_reject_claude_reserved_d6', return_value=None)
        self._patch(cli, '_refuse_other_route_d6_session', return_value=None)
        self._patch(cli, '_delegate_chain_gate', return_value=None)
        store = _ReadOnlyDeveloperStore(self._task())
        self.assertEqual(
            cli.run_task_delegate(
                self._args('opencode', 'proposal', background=True), store=store), 0)
        bg_launch.assert_called_once()

    def test_retry_start_enforces_project_provider(self):
        self._patch(pm_caller, 'check_caller', return_value=None)
        self._patch(start_failure, 'agy_retry_checks',
                    return_value=SimpleNamespace(start_failure=True))
        self._patch(repair_policy, 'start_retries_max', return_value=2)
        dispatch_eval = self._patch(
            cli.worker_dispatch, 'evaluate',
            return_value=SimpleNamespace(allowed=True, reason_code='OWNER_POLICY_ALLOWED'))
        quota = self._patch(cli, '_quota_gate', return_value=(
            None, {'worker_key': 'agy-developer', 'status': 'OK',
                   'observation': None, 'unknown_reason': None}))
        self._patch(cli, '_start_retry_repair_packet', return_value=None)
        retry_args = Namespace(task_id=self.TASK_ID, executor_task=self.EXECUTOR,
                               pm_session='pm-session')
        for setting, code in ((_setting(None), UNDECLARED),
                              (_setting(('claude',)), NOT_ALLOWED)):
            with self.subTest(code=code):
                self.load_trust.return_value = setting
                store = _ReadOnlyDeveloperStore(self._task(failed_profile='agy'))
                with self.assertRaises(LLMToolError) as caught:
                    cli.run_task_retry_start(retry_args, store=store)
                self.assertEqual(caught.exception.code, code)
                self.assertIs(caught.exception.prelaunch_refusal, True)
                dispatch_eval.assert_not_called()
                quota.assert_not_called()
                self._assert_nothing_started(store)

        self.load_trust.return_value = _setting(('agy',))
        store = _ReadOnlyDeveloperStore(self._task(failed_profile='agy'))
        self.assertEqual(cli.run_task_retry_start(retry_args, store=store), 0)
        self.delegates['agy'].assert_called_once()

        os.environ.pop(trust.PROJECT_ENV)
        self.delegates['agy'].reset_mock()
        self.load_trust.reset_mock()
        decide = Mock()
        with patch.object(project_provider_allowance, 'config_provider_allowance', decide):
            store = _ReadOnlyDeveloperStore(
                self._task(project=False, failed_profile='agy'))
            self.assertEqual(cli.run_task_retry_start(retry_args, store=store), 0)
        decide.assert_not_called()
        self.load_trust.assert_not_called()
        self.delegates['agy'].assert_called_once()


if __name__ == '__main__':
    unittest.main()
