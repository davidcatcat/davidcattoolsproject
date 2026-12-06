"""#3662: account-side failed starts do not count toward the Task start allowance.

A true start failure says something about the Task. A no-change quota stop and
an empty status failure are account-side runs that did no work; they must not
spend the Task's allowance at either gate (``task retry-start`` and the
dispatch gate). Records written before this change are judged from their
stored fields.

What runs for real: start_failure.account_side_failure,
start_failure.start_retry_allowance_used, task_submission_cli._start_retry_count,
worker_dispatch.start_retry_prior and, in the wired class, the real
run_task_retry_start, the dispatch gate and the TaskStore field rules.
Test data (Owner #763 A): plain prose and SHA digests only.
"""

import unittest
from unittest.mock import patch

from llmtool import start_failure
from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool import worker_dispatch

import test_start_failure as pure
import test_status_failed_retry_start_3232 as status_fixture
import test_task_retry_start as wired

SOURCE = pure.SOURCE
STATUS_EVIDENCE = status_fixture.EVIDENCE
STATUS_EXECUTION = status_fixture.EXECUTION


def quota_stop(profile='claude', **developer_overrides):
    """A no-change quota stop on a route that writes one (#2367/#3009)."""
    code = start_failure.QUOTA_STOP_CODES[profile]
    overrides = {'provider_profile': profile, 'error_code': code,
                 'changed_files': None, 'no_changes_diagnosis': None,
                 'blocked_reason': None,
                 'progress': {'state': 'QUOTA_EXHAUSTED', 'head_sha': SOURCE,
                              'changed_files': [], 'unfinished_checks': ['UNKNOWN'],
                              'session_id': 'quota-stop-session-1'},
                 'execution': {'status': 'BLOCKED', 'native_session_id': None,
                               'process_exit_code': 1, 'stdout_sha256': 'b' * 64,
                               'cleanup_status': 'CONFIRMED'}}
    overrides.update(developer_overrides)
    return pure.start_failure_record(**overrides)['developer']


def status_failure(**developer_overrides):
    overrides = {'error_code': start_failure.STATUS_FAILURE_CODE,
                 'claude_failure_evidence': dict(STATUS_EVIDENCE),
                 'execution': dict(STATUS_EXECUTION)}
    overrides.update(developer_overrides)
    return pure.start_failure_record(**overrides)['developer']


def true_start_failure(**developer_overrides):
    return pure.start_failure_record(**developer_overrides)['developer']


def archived(developer, retry_id='d' * 32):
    return {'failed_developer': developer, 'record_sha256': 'e' * 64,
            'retry_assignment_id': retry_id, 'd6_head': SOURCE,
            'retried_at': '2026-11-17T00:00:00Z',
            'pm_session_id': 'pm-account-side-fixture'}


def allowed_audit(attempt_id='1' * 32):
    entry = worker_dispatch.audit_entry(worker_dispatch.PolicyDecision(
        'claude-developer', True, 'OWNER_POLICY_ALLOWED', 'a' * 64), 'START_RETRY',
        binding=None)
    entry['attempt_id'] = attempt_id
    return entry


class AccountSidePredicateTests(unittest.TestCase):
    def test_accepts_the_two_shapes_the_retry_checks_admit(self):
        for profile in sorted(start_failure.QUOTA_STOP_CODES):
            with self.subTest(kind='quota', profile=profile):
                self.assertTrue(start_failure.account_side_failure(quota_stop(profile)))
        self.assertTrue(start_failure.account_side_failure(status_failure()))
        # A zero-turn status failure is the same shape.
        self.assertTrue(start_failure.account_side_failure(status_failure(
            claude_failure_evidence=dict(STATUS_EVIDENCE, num_turns=0))))

    def test_refuses_a_true_start_failure_and_every_doubtful_shape(self):
        cases = {
            'true start failure': true_start_failure(),
            'quota changed a file': quota_stop(
                progress=dict(quota_stop()['progress'], changed_files=['src.py'])),
            'quota moved head': quota_stop(
                progress=dict(quota_stop()['progress'], head_sha='d' * 40)),
            'quota no progress': quota_stop(progress=None),
            'quota artifact': quota_stop(artifact='diff'),
            'quota usage': quota_stop(usage={'total_tokens': 10}),
            'quota other native session': quota_stop(
                execution=dict(quota_stop()['execution'],
                               native_session_id='another-session-1')),
            'quota wrong route code': quota_stop(
                profile='claude', error_code='AGY_QUOTA_EXHAUSTED'),
            'status no evidence': status_failure(claude_failure_evidence=None),
            'status artifact': status_failure(artifact='diff'),
            'status usage': status_failure(usage={'total_tokens': 10}),
            'status native session': status_failure(
                execution=dict(STATUS_EXECUTION, native_session_id='native-1')),
            'status cleanup unknown': status_failure(
                execution=dict(STATUS_EXECUTION, cleanup_status='UNKNOWN')),
            'status not an error': status_failure(
                claude_failure_evidence=dict(STATUS_EVIDENCE, is_error=False)),
            'status two turns': status_failure(
                claude_failure_evidence=dict(STATUS_EVIDENCE, num_turns=2)),
            'status turns not int': status_failure(
                claude_failure_evidence=dict(STATUS_EVIDENCE, num_turns=True)),
            'other code with status evidence': status_failure(
                error_code='CLAUDE_NO_CHANGES'),
            'not a record': None,
        }
        for name, developer in cases.items():
            with self.subTest(case=name):
                self.assertFalse(start_failure.account_side_failure(developer))


class StartRetryAllowanceTableTests(unittest.TestCase):
    """The same stored records reach the same answer at both gates."""

    def test_only_true_start_failures_count(self):
        account = quota_stop()
        status = status_failure()
        true = true_start_failure()
        cases = (
            ('empty record', {}, 0),
            # #3662: an account-side retry leaves only an ALLOWED audit entry;
            # without an archive there is no true start failure to count.
            ('one audit without an archive', {'dispatch_audit': [allowed_audit()]}, 0),
            ('two audits without an archive', {'dispatch_audit': [
                allowed_audit('1' * 32), allowed_audit('2' * 32)]}, 0),
            ('one true archive', {'start_failures': [archived(true)]}, 1),
            ('account-side archive', {'start_failures': [archived(account)]}, 0),
            ('status-failure archive', {'start_failures': [archived(status)]}, 0),
            ('true plus account-side', {'start_failures': [
                archived(true, '1' * 32), archived(account, '2' * 32)]}, 1),
            ('two true archives', {'start_failures': [
                archived(true, '1' * 32), archived(true, '2' * 32)]}, 2),
            ('two account-side archives', {'start_failures': [
                archived(account, '1' * 32), archived(status, '2' * 32)]}, 0),
            ('unreadable archive entry', {'start_failures': [
                {'failed_developer': 'not a record'}]}, 1),
            ('unreadable audit', {'dispatch_audit': ['not an audit']}, None),
        )
        for name, fields, expected in cases:
            with self.subTest(case=name):
                record = dict(pure.start_failure_record(), **fields)
                self.assertEqual(
                    start_failure.start_retry_allowance_used(record), expected)
                self.assertEqual(worker_dispatch.start_retry_prior(record), expected)
                self.assertEqual(
                    cli._start_retry_count(record),
                    worker_dispatch.MAX_START_RETRIES_PER_TASK
                    if expected is None else expected)


class AccountSideRetryTests(wired.TaskRetryStartTests):
    """The real retry-start command on account-side failed starts."""

    def quota_developer(self, record, profile='claude'):
        base = quota_stop(profile)
        return dict(base,
                    assignment_id=task_store.new_id(),
                    session_id='dev-' + task_store.new_id(),
                    source_sha=wired.HEAD,
                    progress=dict(base['progress'], head_sha=wired.HEAD),
                    read_paths=list(wired.READ), write_paths=[wired.WRITE],
                    acceptance=list(wired.ACCEPTANCE), egress_basis=wired.EGRESS,
                    owner_assignment_ref=None, executor_task_id=wired.D6)

    def status_developer(self, record):
        return dict(record['developer'], error_code=start_failure.STATUS_FAILURE_CODE,
                    claude_failure_evidence=dict(STATUS_EVIDENCE),
                    execution={
                        'status': 'BLOCKED', 'native_session_id': None,
                        'process_exit_code': 1,
                        'stdout_sha256': wired._sha256('status failure output'),
                        'elapsed_ms': 21805, 'cleanup_status': 'CONFIRMED',
                        'usage_source': 'UNKNOWN', 'source_bytes': None,
                        'source_file_count': None, 'source_manifest_sha256': None})

    def archive(self, failed):
        return {'failed_developer': failed, 'record_sha256': 'd' * 64,
                'retry_assignment_id': task_store.new_id(),
                'd6_head': wired.HEAD, 'retried_at': '2026-11-17T00:00:00Z',
                'pm_session_id': wired.PM_SESSION}

    def test_two_quota_stops_and_one_status_failure_admit_the_next_retry(self):
        # #3495 child C's shape: two archived quota stops, then a status
        # failure that only the account could explain.
        record = self.started_task()
        stored = [self.archive(self.quota_developer(record)),
                  self.archive(self.quota_developer(record))]
        self.store.force(record['task_id'], developer=self.status_developer(record),
                         start_failures=stored)
        before = self.store.get(record['task_id'])
        status, route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        self.assertEqual(len(route.requests), 1)
        after = self.store.get(record['task_id'])
        self.assertEqual(after['start_failures'], before['start_failures'])
        self.assertEqual(after['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertTrue(any(item.get('action') == 'START_RETRY' and
                            item.get('decision') == 'ALLOWED'
                            for item in after['dispatch_audit']))

    def test_archived_account_side_failure_does_not_count_a_true_failure(self):
        record = self.started_task()
        self.store.force(
            record['task_id'],
            start_failures=[self.archive(self.quota_developer(record))])
        status, _route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        after = self.store.get(record['task_id'])
        self.assertEqual(len(after['start_failures']), 2)
        self.assertEqual(after['developer']['state'], 'DEVELOPER_RESPONDED')

    def test_status_failure_with_the_wrong_executor_says_the_account_did_not_answer(self):
        record = self.started_task()
        self.store.force(record['task_id'], developer=self.status_developer(record))
        error = self.assert_refused(record['task_id'], 'START_RETRY_D6_CHANGED',
                                    executor_task='another-d6')
        self.assertIn('the account did not answer', str(error))

    def test_fresh_quota_fail_still_refuses_the_account_side_retry(self):
        record = self.started_task()
        self.store.force(record['task_id'], developer=self.status_developer(record))
        with patch.object(cli.worker_availability, 'quota_refusal',
                          return_value='WORKER_QUOTA_FAIL'):
            error = self.assert_refused(record['task_id'], 'WORKER_QUOTA_FAIL')
        self.assertIn('is FAIL', str(error))
        self.assertIn('the account did not answer', str(error))


def load_tests(loader, tests, pattern):
    # Run this module's own tests only, not the inherited TaskRetryStartTests.
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(AccountSidePredicateTests))
    suite.addTests(loader.loadTestsFromTestCase(StartRetryAllowanceTableTests))
    for name in loader.getTestCaseNames(AccountSideRetryTests):
        if name in AccountSideRetryTests.__dict__:
            suite.addTest(AccountSideRetryTests(name))
    return suite


if __name__ == '__main__':
    unittest.main()
