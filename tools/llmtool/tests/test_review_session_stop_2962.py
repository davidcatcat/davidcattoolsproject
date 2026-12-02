"""#2962: a recorded review result stops the claude-reviewer background session.

Every case replaces the Claude executable or its runner; no real session, model
or network call is made.
"""
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from llmtool import review_result, review_session_stop, task_store
from llmtool.errors import LLMToolError
import test_review_result as rr


SESSION = '2b128608-8b94-4c12-96b9-e6cdf9a388c7'
OTHER_SESSION = '3c239719-0000-4000-8000-000000000000'
CLI = '/synthetic/bin/claude'


class _Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = os.path.realpath(temp.name)
        self.account = os.path.join(self.root, 'reviewer-account')
        os.mkdir(self.account, 0o700)
        self.calls = []
        self.events_at_stop = []
        self.exit_code = 0
        self.failure = None
        for name, change in (('_run', {'side_effect': self.fake_run}),
                             ('_claude_executable', {'return_value': CLI})):
            patcher = patch.object(review_session_stop, name, **change)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.build()

    def build(self, state='DISPATCHED', name='store', bound=SESSION,
              account_mode='DEFAULT_SECOND_ACCOUNT', account=None):
        """One claim in ``state`` whose Reviewer D6 binds the session ``bound``.

        ``account`` is the account name the dispatch recorded on the claim. The
        store keeps it unchanged across claim transitions, so it is on the claim
        from the moment the record is created, as review dispatch writes it.
        """
        root = Path(self.root, name)
        root.mkdir(mode=0o700)
        create = task_store.TaskStore.create

        def create_with_account(instance, new_record):
            if account is not None:
                new_record = dict(new_record, review_dispatch_claim=[
                    dict(item, account=account)
                    for item in new_record['review_dispatch_claim']])
            return create(instance, new_record)

        with patch.object(task_store.TaskStore, 'create', create_with_account):
            store = rr._store(root, claim_state='CLAIMED', account_mode=account_mode)
        record = store.get(rr.TASK)
        if state != 'CLAIMED':
            claim = dict(record['review_dispatch_claim'][0], state=state,
                         native_session_id=SESSION)
            store.compare_and_update(
                rr.TASK, expected={'record_sha256': record['record_sha256']},
                review_dispatch_claim=[claim])
        self.common = rr._bind_reviewer(str(root), native_session_id=bound)
        self.digest = record['task_binding']['contract_digest']
        self.persisted = store
        self.store = rr.FamilyStore(store, 'codex')

    def fake_run(self, argv, env):
        self.calls.append((argv, env))
        self.events_at_stop.append(
            len(self.persisted.get(rr.TASK).get('completion_events') or ()))
        if self.failure is not None:
            raise self.failure
        return self.exit_code

    def comment(self, status='PASS', **kwargs):
        comment = rr._comment(status, **kwargs)
        comment['body'] = comment['body'].replace(rr.CONTRACT, self.digest)
        return comment

    def record(self, comments, **kwargs):
        kwargs.setdefault('config_dir', self.account)
        kwargs.setdefault('common_dir', self.common)
        return review_result.record_review_result(
            store=self.store, task_id=rr.TASK, executor_task=rr.EXECUTOR,
            pr_number=rr.PR, github_get=lambda _path: comments, **kwargs)

    def claim(self):
        return self.persisted.get(rr.TASK)['review_dispatch_claim'][0]

    def set_agent(self, agent_id):
        path = Path(self.common, 'llmtool-worktrees', rr.REVIEWER + '.json')
        value = json.loads(path.read_text(encoding='utf-8'))
        value['trusted_agent_id'] = agent_id
        path.write_text(json.dumps(value), encoding='utf-8')


class PendingClaimTests(_Base):
    def test_no_verdict_yet_stops_nothing(self):
        self.assertEqual(self.record([]), {'state': 'NOT_READY', 'event': None})
        self.assertEqual(self.calls, [])

    def test_claimed_claim_stops_nothing(self):
        self.build('CLAIMED', 'claimed')
        result = self.record([self.comment()])
        self.assertNotIn('reviewer_session_stop', result)
        self.assertEqual(self.calls, [])

    def test_unsettled_unknown_claim_stops_nothing(self):
        self.build('UNKNOWN', 'unknown')
        result = self.record([self.comment('FIX')])
        self.assertEqual(result['state'], 'REVIEW_FAIL')
        self.assertEqual(self.claim()['state'], 'UNKNOWN')
        self.assertNotIn('reviewer_session_stop', result)
        self.assertEqual(self.calls, [])


class CompletedReviewTests(_Base):
    def test_recorded_verdict_stops_the_session_after_the_event(self):
        for status, state in (('PASS', 'REVIEW_PASS'), ('FIX', 'REVIEW_FAIL')):
            with self.subTest(status=status):
                self.build(name=status)
                self.calls.clear()
                self.events_at_stop.clear()
                result = self.record([self.comment(status)])
                self.assertEqual(result['state'], state)
                self.assertEqual(result['reviewer_session_stop'], {'state': 'STOPPED'})
                ((argv, env),) = self.calls
                self.assertEqual(argv, [CLI, 'stop', SESSION])
                self.assertEqual(env['CLAUDE_CONFIG_DIR'], self.account)
                self.assertEqual(self.events_at_stop, [1])
                # The claim still names the conversation.
                self.assertEqual(self.claim()['state'], 'DISPATCHED')
                self.assertEqual(self.claim()['native_session_id'], SESSION)

    def test_done_session_without_a_verdict_is_stopped_after_the_blocked_event(self):
        result = self.record([], reviewer_session_done=True)
        self.assertEqual(result['state'], 'REVIEW_BLOCKED')
        self.assertEqual(result['reviewer_session_stop'], {'state': 'STOPPED'})
        self.assertEqual(self.events_at_stop, [1])

    def test_settled_unknown_claim_is_stopped(self):
        self.build('UNKNOWN', 'settled')
        result = self.record([self.comment()])
        self.assertEqual(self.claim()['state'], 'DISPATCHED')
        self.assertEqual(result['reviewer_session_stop'], {'state': 'STOPPED'})
        self.assertEqual(len(self.calls), 1)

    def test_replay_tries_the_stop_again(self):
        comment = self.comment()
        self.exit_code = 1
        first = self.record([comment])
        self.exit_code = 0
        second = self.record([comment])
        self.assertFalse(second['created'])
        self.assertEqual(first['reviewer_session_stop']['state'], 'FAILED')
        self.assertEqual(second['reviewer_session_stop'], {'state': 'STOPPED'})
        self.assertEqual(len(self.calls), 2)

    def test_completed_codex_claim_stops_nothing(self):
        self.build('CLAIMED', 'codex', account_mode='CODEX_CLI')
        record = self.persisted.get(rr.TASK)
        text = rr._comment(actor='Codex')['body'].replace(rr.CONTRACT, self.digest)
        completed = dict(record['review_dispatch_claim'][0], state='COMPLETED',
                         native_session_id=SESSION)
        completed['review_result'] = {
            'task_id': rr.TASK, 'run_id': rr.RUN, 'contract_digest': self.digest,
            'head': rr.HEAD, 'verdict': 'PASS', 'review_text': text}
        self.persisted.compare_and_update(
            rr.TASK, expected={'record_sha256': record['record_sha256']},
            review_dispatch_claim=[completed])
        self.store = rr.FamilyStore(self.persisted, 'claude')
        result = self.record([])
        self.assertEqual(result['state'], 'REVIEW_PASS')
        self.assertNotIn('reviewer_session_stop', result)
        self.assertEqual(self.calls, [])

    def test_other_reviewer_d6_stops_nothing(self):
        for agent_id in ('codex-reviewer', 'agy-reviewer'):
            with self.subTest(agent_id=agent_id):
                self.build(name=agent_id)
                self.set_agent(agent_id)
                result = self.record([self.comment()])
                self.assertEqual(result['state'], 'REVIEW_PASS')
                self.assertNotIn('reviewer_session_stop', result)
                self.assertEqual(self.calls, [])

    def test_failed_recording_stops_nothing(self):
        with patch.object(self.persisted, 'record_completion_event',
                          side_effect=LLMToolError('synthetic store failure')):
            with self.assertRaises(LLMToolError):
                self.record([self.comment()])
        self.assertEqual(self.calls, [])


class StopFailureTests(_Base):
    def assert_failure_changes_nothing_else(self, name, expected):
        self.build(name=name)
        result = self.record([self.comment()])
        self.assertEqual(result.pop('reviewer_session_stop'), expected)
        self.assertEqual(result['state'], 'REVIEW_PASS')
        self.assertTrue(result['created'])
        self.assertEqual((result['comment_id'], result['head'], result['version']),
                         (7, rr.HEAD, 1))
        task = self.persisted.get(rr.TASK)
        (event,) = task['completion_events']
        self.assertEqual(event['event_id'], result['event_id'])
        self.assertEqual(self.claim()['state'], 'DISPATCHED')

    def test_cli_failures_are_metadata_only(self):
        for name, exit_code, failure, expected in (
                ('exit', 3, None,
                 {'state': 'FAILED', 'reason': 'STOP_EXIT_NONZERO', 'exit': 3}),
                ('timeout', 0, subprocess.TimeoutExpired('claude', 15),
                 {'state': 'FAILED', 'reason': 'STOP_TIMEOUT'}),
                ('os', 0, OSError('synthetic'),
                 {'state': 'FAILED', 'reason': 'CLAUDE_CLI_UNAVAILABLE'}),
                ('other', 0, RuntimeError('synthetic'),
                 {'state': 'FAILED', 'reason': 'STOP_FAILED'})):
            with self.subTest(name=name):
                self.exit_code, self.failure = exit_code, failure
                self.assert_failure_changes_nothing_else(name, expected)

    def test_missing_cli_is_metadata_only(self):
        with patch.object(review_session_stop, '_claude_executable', return_value=None):
            self.assert_failure_changes_nothing_else(
                'missing', {'state': 'FAILED', 'reason': 'CLAUDE_CLI_UNAVAILABLE'})
        self.assertEqual(self.calls, [])

    def test_unbound_or_unreadable_session_is_never_stopped(self):
        expected = {'state': 'FAILED', 'reason': 'REVIEWER_SESSION_UNVERIFIED'}
        for name, bound in (('unbound', None), ('different', OTHER_SESSION)):
            with self.subTest(name=name):
                self.build(name=name, bound=bound)
                result = self.record([self.comment()])
                self.assertEqual(result['state'], 'REVIEW_PASS')
                self.assertEqual(result['reviewer_session_stop'], expected)
        self.build(name='unreadable')
        result = self.record([self.comment()],
                             common_dir=os.path.join(self.root, 'absent'))
        self.assertEqual(result['reviewer_session_stop'], expected)
        self.assertEqual(self.calls, [])


class AccountTests(_Base):
    def record_with_role(self, role):
        # No explicit directory: the usage step is replaced so no real account is read.
        with patch.object(review_result, '_record_claude_claim_usage'), \
                patch.object(review_session_stop.role_config, 'resolve_role',
                             **role) as resolve:
            result = self.record([self.comment()], config_dir=None)
        resolve.assert_called_once_with('reviewer')
        return result

    def test_reviewer_role_account_replaces_the_callers(self):
        caller = os.path.join(self.root, 'pm-account')
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': caller}):
            result = self.record_with_role({'return_value': {
                'source': 'roles', 'provider': 'claude', 'config_dir': self.account}})
        self.assertEqual(result['reviewer_session_stop'], {'state': 'STOPPED'})
        self.assertEqual(self.calls[0][1]['CLAUDE_CONFIG_DIR'], self.account)

    def test_default_account_is_selected_by_home_alone(self):
        home = pwd.getpwuid(os.getuid()).pw_dir
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': self.account}):
            result = self.record_with_role({'return_value': {
                'source': 'roles', 'provider': 'claude',
                'config_dir': os.path.join(home, '.claude')}})
        self.assertEqual(result['reviewer_session_stop'], {'state': 'STOPPED'})
        env = self.calls[0][1]
        self.assertEqual(env['HOME'], home)
        self.assertNotIn('CLAUDE_CONFIG_DIR', env)

    def test_unusable_role_account_stops_nothing(self):
        usable = {'source': 'roles', 'provider': 'claude', 'config_dir': self.account}
        for name, role in (
                ('builtin', {'return_value': dict(usable, source='builtin')}),
                ('provider', {'return_value': dict(usable, provider='codex')}),
                ('directory', {'return_value': dict(usable, config_dir=None)}),
                ('error', {'side_effect': LLMToolError('synthetic role failure')})):
            with self.subTest(name=name):
                self.build(name=name)
                result = self.record_with_role(role)
                self.assertEqual(result['state'], 'REVIEW_PASS')
                self.assertEqual(result['reviewer_session_stop'],
                                 {'state': 'FAILED',
                                  'reason': 'REVIEWER_ACCOUNT_UNAVAILABLE'})
        self.assertEqual(self.calls, [])


class RecordedAccountTests(_Base):
    """The claim's recorded account selects the stop environment, never the current role."""

    def setUp(self):
        super().setUp()
        self.other = os.path.join(self.root, 'current-role-account')
        os.mkdir(self.other, 0o700)
        self.resolved = []

    def fake_resolve(self, role, cli=None):
        self.resolved.append((role, cli))
        if cli is None:
            return {'source': 'roles', 'provider': 'claude', 'config_dir': self.other}
        if cli['account'] == 'account-alpha':
            return {'source': 'roles', 'provider': 'claude', 'config_dir': self.account}
        if cli['account'] == 'account-default':
            return {'source': 'roles', 'provider': 'claude',
                    'config_dir': os.path.join(pwd.getpwuid(os.getuid()).pw_dir, '.claude')}
        if cli['account'] == 'account-codex':
            return {'source': 'roles', 'provider': 'codex', 'config_dir': self.account}
        if cli['account'] == 'account-builtin':
            return {'source': 'builtin', 'provider': 'claude', 'config_dir': self.account}
        if cli['account'] == 'account-nodir':
            return {'source': 'roles', 'provider': 'claude', 'config_dir': None}
        raise LLMToolError('synthetic unconfigured account')

    def record_with_resolver(self, **kwargs):
        with patch.object(review_result, '_record_claude_claim_usage'), \
                patch.object(review_session_stop.role_config, 'resolve_role',
                             side_effect=self.fake_resolve):
            return self.record([self.comment()], **kwargs)

    def test_recorded_account_wins_over_the_current_role(self):
        self.build(name='a', account='account-alpha')
        result = self.record_with_resolver(config_dir=None)
        self.assertEqual(result['reviewer_session_stop'], {'state': 'STOPPED'})
        ((argv, env),) = self.calls
        self.assertEqual(argv, [CLI, 'stop', SESSION])
        self.assertEqual(env['CLAUDE_CONFIG_DIR'], self.account)
        self.assertIn(('reviewer', {'account': 'account-alpha'}), self.resolved)
        self.assertNotIn(('reviewer', None), self.resolved)

    def test_recorded_account_wins_over_a_conflicting_caller_directory(self):
        self.build(name='caller', account='account-alpha')
        caller = os.path.join(self.root, 'caller-account')
        os.mkdir(caller, 0o700)
        result = self.record_with_resolver(config_dir=caller)
        self.assertEqual(result['reviewer_session_stop'], {'state': 'STOPPED'})
        self.assertEqual(self.calls[0][1]['CLAUDE_CONFIG_DIR'], self.account)

    def test_recorded_default_account_is_selected_by_home_alone(self):
        home = pwd.getpwuid(os.getuid()).pw_dir
        self.build(name='default', account='account-default')
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': self.other}):
            result = self.record_with_resolver(config_dir=None)
        self.assertEqual(result['reviewer_session_stop'], {'state': 'STOPPED'})
        env = self.calls[0][1]
        self.assertEqual(env['HOME'], home)
        self.assertNotIn('CLAUDE_CONFIG_DIR', env)

    def test_unusable_recorded_account_stops_nothing_and_keeps_the_verdict(self):
        for name in ('account-unknown', 'account-codex', 'account-builtin',
                     'account-nodir'):
            with self.subTest(account=name):
                self.build(name=name, account=name)
                # Neither the caller's directory nor the current role is a fallback.
                result = self.record_with_resolver(config_dir=self.account)
                self.assertEqual(result['state'], 'REVIEW_PASS')
                self.assertTrue(result['created'])
                self.assertEqual(result['reviewer_session_stop'],
                                 {'state': 'FAILED',
                                  'reason': 'REVIEWER_ACCOUNT_UNAVAILABLE'})
                self.assertEqual(len(self.persisted.get(rr.TASK)['completion_events']), 1)
        self.assertEqual(self.calls, [])

    def test_malformed_recorded_account_stops_nothing(self):
        for name, value in (('empty', ''), ('number', 7)):
            with self.subTest(account=name):
                self.build(name=name)
                claim = dict(self.claim(), account=value)
                self.assertEqual(review_session_stop.stop_reviewer_session(
                    claim, config_dir=self.account,
                    resolve_common_dir=lambda: self.common),
                    {'state': 'FAILED', 'reason': 'REVIEWER_ACCOUNT_UNAVAILABLE'})
        self.assertEqual(self.calls, [])


class StopCommandTests(unittest.TestCase):
    def test_runner_passes_arguments_and_environment_and_returns_the_exit_code(self):
        with tempfile.TemporaryDirectory() as temp:
            script = Path(temp, 'claude')
            script.write_text(
                '#!' + sys.executable + ' -B\n'
                'import os, sys\n'
                "ok = sys.argv[1:] == ['stop', os.environ.get('EXPECTED_SESSION')]\n"
                'sys.exit(0 if ok else 3)\n')
            script.chmod(0o700)
            argv = [str(script), 'stop', SESSION]
            self.assertEqual(review_session_stop._run(
                argv, dict(os.environ, EXPECTED_SESSION=SESSION)), 0)
            self.assertEqual(review_session_stop._run(
                argv, dict(os.environ, EXPECTED_SESSION=OTHER_SESSION)), 3)


if __name__ == '__main__':
    unittest.main()
