"""#3662: account-side failures do not count toward a Task's start allowance.

The predicate is read from a stored failed Developer record alone. The retry
command and the dispatch gate share its count. A retry admitted while the
store's archive is full persists without a third archive entry. A refusal of
an account-side retry says the account did not answer.

Test data (Owner #763 A): plain English prose and SHA-like hex fixtures only.
No credential-shaped strings.
"""

import unittest

from llmtool import start_failure
from llmtool import task_submission_cli as cli
from llmtool import worker_dispatch
from llmtool.errors import LLMToolError

import test_task_retry_start as wired


SOURCE = 'a' * 40
RECORD_SHA = 'e' * 64
STATUS_EVIDENCE = {'subtype': 'SUCCESS', 'is_error': True, 'num_turns': 1,
                   'duration_ms': 3323, 'process_exit_code': 1}
STATUS_EXECUTION = {'status': 'BLOCKED', 'native_session_id': None,
                    'process_exit_code': 1, 'stdout_sha256': 'b' * 64,
                    'cleanup_status': 'CONFIRMED'}


def failed_developer(**overrides):
    developer = {
        'assignment_id': '3' * 32, 'selection_source': 'PM', 'state': 'BLOCKED',
        'provider_profile': 'claude', 'provider_type': 'claude-cli',
        'model': 'claude-test-1',
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'session_id': 'dev-first', 'source_sha': SOURCE,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': ['src.py'], 'write_paths': ['src.py'],
        'acceptance': ['the focused test passes'],
        'egress_basis': 'Plain project text.',
        'artifact': None, 'artifact_sha256': None, 'usage': None,
        'error_code': 'CLAUDE_CONFIG_INVALID', 'execution': None,
        'owner_assignment_ref': None, 'executor_task_id': 'executor-3662',
    }
    developer.update(overrides)
    return developer


def quota_stopped(profile='claude', **overrides):
    code = {'claude': 'CLAUDE_QUOTA_EXHAUSTED',
            'agy': 'AGY_QUOTA_EXHAUSTED'}[profile]
    developer = failed_developer(
        provider_profile=profile, error_code=code,
        changed_files=None, no_changes_diagnosis=None, blocked_reason=None,
        progress={'state': 'QUOTA_EXHAUSTED', 'head_sha': SOURCE,
                  'changed_files': [], 'unfinished_checks': ['UNKNOWN'],
                  'session_id': 'quota-stop-session-1'},
        execution={'status': 'BLOCKED', 'native_session_id': None,
                   'process_exit_code': 1, 'stdout_sha256': 'b' * 64,
                   'cleanup_status': 'CONFIRMED'})
    developer.update(overrides)
    return developer


def status_failed(**overrides):
    developer = failed_developer(
        error_code='CLAUDE_STATUS_FAILED',
        claude_failure_evidence=dict(STATUS_EVIDENCE),
        execution=dict(STATUS_EXECUTION))
    developer.update(overrides)
    return developer


def archive_entry(failed, retry_id, **overrides):
    entry = {'failed_developer': failed, 'record_sha256': RECORD_SHA,
             'retry_assignment_id': retry_id, 'd6_head': SOURCE,
             'retried_at': '2026-12-06T00:00:00Z',
             'pm_session_id': 'pm-account-side-fixture'}
    entry.update(overrides)
    return entry


def audit_entry(assignment_id=None, decision='ALLOWED', **overrides):
    entry = {'attempt_id': '1' * 32, 'worker_key': 'claude-developer',
             'action': 'START_RETRY', 'decision': decision,
             'reason_code': 'OWNER_POLICY_ALLOWED', 'policy_sha256': 'f' * 64,
             'at': '2026-12-06T00:00:00Z'}
    if assignment_id is not None:
        entry['assignment_id'] = assignment_id
    entry.update(overrides)
    return entry


class AccountSidePredicateTests(unittest.TestCase):
    def test_predicate_accepts_the_two_shapes_on_their_routes(self):
        for developer in (quota_stopped('claude'), quota_stopped('agy'),
                          status_failed()):
            with self.subTest(profile=developer['provider_profile'],
                              code=developer['error_code']):
                self.assertTrue(start_failure.account_side_failure(developer))

    def test_true_start_and_malformed_shapes_are_not_account_side(self):
        cases = {
            'true start failure': failed_developer(),
            'quota changed a file': quota_stopped(
                progress=dict(quota_stopped()['progress'], changed_files=['src.py'])),
            'quota has an artifact': quota_stopped(artifact='diff'),
            'quota incomplete': quota_stopped(
                progress={'state': 'QUOTA_EXHAUSTED'}),
            'status two turns': status_failed(
                claude_failure_evidence=dict(STATUS_EVIDENCE, num_turns=2)),
            'status has usage': status_failed(usage={'total_tokens': 10}),
            'status opened a session': status_failed(execution=dict(
                STATUS_EXECUTION, native_session_id='session-name')),
            'other route status code': status_failed(
                provider_profile='agy', error_code='AGY_STATUS_FAILED'),
            'not a record': None,
        }
        for name, developer in cases.items():
            with self.subTest(case=name):
                self.assertFalse(start_failure.account_side_failure(developer))


class AllowanceCountTableTests(unittest.TestCase):
    """The same records reach the same count in the command and the gate."""

    def record(self, stored=(), audit=()):
        return {'start_failures': list(stored), 'dispatch_audit': list(audit)}

    def test_table_runs_the_same_records_against_both_gates(self):
        true_one = archive_entry(failed_developer(), '1' * 32)
        true_two = archive_entry(failed_developer(
            assignment_id='4' * 32, session_id='dev-second'), '2' * 32)
        account_one = archive_entry(quota_stopped(), '3' * 32)
        account_two = archive_entry(status_failed(
            assignment_id='5' * 32, session_id='dev-third'), '4' * 32)
        cases = (
            ('empty', self.record(), 0),
            ('one true', self.record([true_one]), 1),
            ('two true', self.record([true_one, true_two]), 2),
            ('two account side', self.record([account_one, account_two]), 0),
            ('one true one account side',
             self.record([true_one, account_one]), 1),
            ('legacy audits match archived retries',
             self.record([true_one], [audit_entry()]), 1),
            ('two true with matching audits',
             self.record([true_one, true_two],
                         [audit_entry('1' * 32), audit_entry('2' * 32)]), 2),
            ('audit-only retry counts as true',
             self.record([account_one, account_two],
                         [audit_entry('9' * 32)]), 1),
            ('two audit-only retries reach the allowance',
             self.record([account_one, account_two],
                         [audit_entry('9' * 32), audit_entry('8' * 32)]), 2),
            ('marked account-side audit is not a true failure',
             self.record([account_one, account_two], [audit_entry(
                 '9' * 32,
                 reason_code=start_failure.ACCOUNT_SIDE_RETRY_REASON)]), 0),
            ('unreadable archive entry reaches the allowance',
             self.record([{'failed_developer': None}]), 2),
            ('unreadable archive record reaches the allowance',
             self.record(['not an entry']), 2),
            ('unreadable audit record reaches the allowance',
             self.record([true_one], ['not an entry']), 2),
        )
        limit = worker_dispatch.MAX_START_RETRIES_PER_TASK
        for name, record, expected in cases:
            with self.subTest(case=name):
                self.assertEqual(
                    start_failure.retry_allowance_count(record, limit), expected)
                self.assertEqual(cli._start_retry_count(record), expected)
                self.assertEqual(
                    worker_dispatch._start_retry_prior_count(record), expected)


class AccountSideRetryStartTests(wired.TaskRetryStartTests):
    """The real retry-start command with a full legacy archive."""

    def test_two_legacy_account_side_entries_then_true_failure_retries(self):
        record = self.started_task()
        first = quota_stopped(assignment_id='a' * 32, session_id='dev-old-a')
        second = status_failed(assignment_id='b' * 32, session_id='dev-old-b')
        stored = [archive_entry(first, 'c' * 32), archive_entry(second, 'd' * 32)]
        self.store.force(record['task_id'], start_failures=stored)
        record = self.store.get(record['task_id'])
        failed = record['developer']

        status, route = self.retry(record['task_id'])

        self.assertEqual(status, 0)
        self.assertEqual(len(route.requests), 1)
        after = self.store.get(record['task_id'])
        self.assertEqual(after['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(after['completion'], record['completion'])
        for field in ('source_sha', 'executor_task_id', 'read_paths',
                      'write_paths', 'acceptance', 'egress_basis',
                      'owner_assignment_ref'):
            self.assertEqual(after['developer'][field], failed[field], field)
        # #3662 F1: the store's ceiling is kept; the admitted retry still lands.
        self.assertEqual(after['start_failures'], stored)
        self.assertEqual(len(after['start_failures']), 2)
        start = [item for item in after['dispatch_audit']
                 if item['action'] == 'START_RETRY']
        self.assertEqual((start[-1]['decision'], start[-1]['assignment_id']),
                         ('ALLOWED', after['developer']['assignment_id']))
        # The omitted true retry is still counted, so the allowance is not reset.
        self.assertEqual(cli._start_retry_count(after), 1)

    def test_two_quota_stops_and_a_status_failure_then_the_next_retry(self):
        record = self.started_task()
        quota_a = quota_stopped(assignment_id='a' * 32, session_id='dev-old-a')
        quota_b = quota_stopped(assignment_id='b' * 32, session_id='dev-old-b')
        stored = [archive_entry(quota_a, 'c' * 32),
                  archive_entry(quota_b, 'd' * 32)]
        self.store.force(record['task_id'], start_failures=stored)
        record = self.status_failed(self.store.get(record['task_id']))

        status, route = self.retry(record['task_id'])

        self.assertEqual(status, 0)
        self.assertEqual(len(route.requests), 1)
        after = self.store.get(record['task_id'])
        self.assertEqual(after['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(after['start_failures'], stored)
        # The retry itself was of an account-side failure, so it adds no count.
        self.assertEqual(cli._start_retry_count(after), 0)

    def test_account_side_policy_refusal_says_the_account_did_not_answer(self):
        record = self.status_failed(self.started_task())
        with self._paused_policy():
            error = self.assert_refused(
                record['task_id'], 'worker dispatch denied',
                error=worker_dispatch.WorkerDispatchDenied)
        self.assertEqual(error.dispatch_code, 'OWNER_PAUSED')
        self.assertIn('the account did not answer', str(error))

    def test_account_side_repair_packet_refusal_says_the_account_did_not_answer(self):
        record = self.status_failed(self.started_task())
        self.store.force(record['task_id'], repair_packet='{}')
        with self.assertRaises(LLMToolError) as raised:
            self.retry(record['task_id'])
        self.assertTrue(str(raised.exception).startswith(
            'START_RETRY_REPAIR_CLAIM_INVALID'))
        self.assertIn('the account did not answer', str(raised.exception))

    def status_failed(self, record, **extra):
        failed = dict(record['developer'], error_code='CLAUDE_STATUS_FAILED',
                      claude_failure_evidence=dict(STATUS_EVIDENCE),
                      execution=dict(STATUS_EXECUTION))
        failed.update(extra)
        self.store.force(record['task_id'], developer=failed)
        return self.store.get(record['task_id'])

    def _paused_policy(self):
        from unittest.mock import patch
        paused = worker_dispatch.PolicyDecision(
            'claude-developer', False, 'OWNER_PAUSED', 'f' * 64)
        return patch.object(worker_dispatch, 'evaluate', return_value=paused)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(AccountSidePredicateTests))
    suite.addTests(loader.loadTestsFromTestCase(AllowanceCountTableTests))
    for name in loader.getTestCaseNames(AccountSideRetryStartTests):
        if name in AccountSideRetryStartTests.__dict__:
            suite.addTest(AccountSideRetryStartTests(name))
    return suite


if __name__ == '__main__':
    unittest.main()
