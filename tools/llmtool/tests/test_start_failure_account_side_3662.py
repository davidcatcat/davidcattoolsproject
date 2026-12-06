"""#3662 item 1: account-side failures do not spend the Task's start allowance.

An account-side failure is a run that did no work because the account did not
answer: a no-change quota stop or an empty status failure. The retry-start
command and the START_RETRY dispatch gate read the same predicate and the same
count, so an archived account-side failure never blocks the next retry while a
true start failure still counts exactly as before.

What runs for real: start_failure.account_side_failure and start_retry_count,
task_submission_cli._start_retry_count, run_task_retry_start, the Claude
delegate, the dispatch gate (worker_dispatch.authorize_task_store_change with
START_RETRY) and the #2188 TaskStore field rules, which GateStore below calls
on every write. What is injected: the route runner, the live D6 probe, the D6
registry and Git reads, the Owner policy decision, the PM caller check, the
quota read and the chain lock (passed through).

Test data (Owner #763 A): plain English prose and SHA digests of fixed prose
only. No credential-shaped strings.
"""

import copy
import unittest
from unittest.mock import patch

from llmtool import start_failure
from llmtool import task_submission_cli as cli
from llmtool import worker_dispatch
from llmtool.errors import LLMToolError

import test_start_failure as pure
import test_task_retry_start as wired

STATUS_EVIDENCE = {'subtype': 'SUCCESS', 'is_error': True, 'num_turns': 1,
                   'duration_ms': 3323, 'process_exit_code': 1}
STATUS_EXECUTION = {
    'status': 'BLOCKED', 'native_session_id': None, 'process_exit_code': 1,
    'stdout_sha256': 'b' * 64, 'elapsed_ms': 21805, 'cleanup_status': 'CONFIRMED',
    'usage_source': 'UNKNOWN', 'source_bytes': None,
    'source_file_count': None, 'source_manifest_sha256': None}
NOW = '2026-12-06T00:00:00Z'


def status_developer(**overrides):
    developer = pure.failed_developer(
        error_code='CLAUDE_STATUS_FAILED',
        claude_failure_evidence=dict(STATUS_EVIDENCE),
        execution=dict(STATUS_EXECUTION))
    developer.update(overrides)
    return developer


def archive_entry(failed, retry_id, *, record_sha256='d' * 64):
    return {'failed_developer': failed, 'record_sha256': record_sha256,
            'retry_assignment_id': retry_id, 'd6_head': wired.HEAD,
            'retried_at': NOW, 'pm_session_id': wired.PM_SESSION}


def audit_entry(*, assignment_id=None, reason='OWNER_POLICY_ALLOWED',
                action='START_RETRY', decision='ALLOWED'):
    entry = {'attempt_id': 'a' * 32, 'worker_key': 'claude-developer',
             'action': action, 'decision': decision, 'reason_code': reason,
             'policy_sha256': wired._sha256('account side policy'), 'at': NOW}
    if assignment_id is not None:
        entry['assignment_id'] = assignment_id
    return entry


class AccountSidePredicateTests(unittest.TestCase):
    def test_both_account_side_shapes_are_recognised(self):
        self.assertTrue(start_failure.account_side_failure(
            pure.quota_stop_record()['developer']))
        self.assertTrue(start_failure.account_side_failure(
            pure.quota_stop_record(provider_profile='agy',
                                   error_code='AGY_QUOTA_EXHAUSTED')['developer']))
        self.assertTrue(start_failure.account_side_failure(status_developer()))
        self.assertTrue(start_failure.account_side_failure(
            status_developer(claude_failure_evidence=dict(STATUS_EVIDENCE, num_turns=0))))

    def test_a_true_start_failure_and_malformed_records_are_not_account_side(self):
        self.assertFalse(start_failure.account_side_failure(pure.failed_developer()))
        for bad in (None, [], 'plain text', 7):
            with self.subTest(bad=bad):
                self.assertFalse(start_failure.account_side_failure(bad))

    def test_a_quota_stop_with_changed_files_is_not_account_side(self):
        quota = pure.quota_stop_record()['developer']
        progress = dict(quota['progress'], changed_files=['src.py'])
        self.assertFalse(start_failure.account_side_failure(
            dict(quota, progress=progress)))

    def test_a_status_failure_after_work_is_not_account_side(self):
        self.assertFalse(start_failure.account_side_failure(
            status_developer(claude_failure_evidence=dict(STATUS_EVIDENCE, num_turns=2))))
        self.assertFalse(start_failure.account_side_failure(
            status_developer(usage={'total_tokens': 10})))
        self.assertFalse(start_failure.account_side_failure(
            status_developer(execution=dict(STATUS_EXECUTION,
                                            native_session_id='native-session-1'))))


class StartRetryCountTests(unittest.TestCase):
    def test_account_side_archive_and_legacy_audit_entries_do_not_count(self):
        quota_one = pure.quota_stop_record(session_id='quota-session-1')['developer']
        quota_two = pure.quota_stop_record(session_id='quota-session-2')['developer']
        record = {
            'start_failures': [
                archive_entry(quota_one, '1' * 32),
                archive_entry(quota_two, '2' * 32),
            ],
            'dispatch_audit': [
                audit_entry(assignment_id='1' * 32),
                audit_entry(assignment_id='2' * 32),
            ],
        }
        self.assertEqual(start_failure.start_retry_count(record), 0)
        self.assertEqual(cli._start_retry_count(record), 0)

    def test_true_start_failures_still_count(self):
        failed_one = pure.failed_developer(assignment_id='3' * 32, session_id='dev-one')
        failed_two = pure.failed_developer(assignment_id='4' * 32, session_id='dev-two')
        record = {
            'start_failures': [
                archive_entry(failed_one, '1' * 32),
                archive_entry(failed_two, '2' * 32),
            ],
            'dispatch_audit': [
                audit_entry(assignment_id='1' * 32),
                audit_entry(assignment_id='2' * 32),
            ],
        }
        self.assertEqual(start_failure.start_retry_count(record), 2)
        self.assertEqual(cli._start_retry_count(record),
                         worker_dispatch.MAX_START_RETRIES_PER_TASK)

    def test_audit_only_records_count_and_account_side_audit_does_not(self):
        record = {'dispatch_audit': [audit_entry(), audit_entry()]}
        self.assertEqual(start_failure.start_retry_count(record), 2)
        record = {'dispatch_audit': [
            audit_entry(reason=start_failure.ACCOUNT_SIDE_RETRY_REASON)]}
        self.assertEqual(start_failure.start_retry_count(record), 0)

    def test_unreadable_evidence_is_the_limit(self):
        cases = [
            {'start_failures': None},
            {'dispatch_audit': None},
            {'dispatch_audit': ['not an audit record']},
        ]
        for record in cases:
            with self.subTest(record=record):
                self.assertIsNone(start_failure.start_retry_count(record))
                self.assertEqual(cli._start_retry_count(record),
                                 worker_dispatch.MAX_START_RETRIES_PER_TASK)

    def test_an_unreadable_archive_entry_is_the_limit(self):
        record = {'start_failures': ['not an archive entry']}
        self.assertIsNone(start_failure.start_retry_count(record))
        self.assertEqual(cli._start_retry_count(record),
                         worker_dispatch.MAX_START_RETRIES_PER_TASK)
        record = {'start_failures': [{'failed_developer': 'not a developer'}]}
        self.assertIsNone(start_failure.start_retry_count(record))

    def test_retry_start_and_the_gate_reach_the_same_answer_for_one_table(self):
        source = pure.SOURCE

        def completion():
            return {'state': 'WAITING_EXECUTOR', 'executor_task_id': pure.D6,
                    'evidence': {'source_sha': source, 'result_head': None}}

        def retry_of(failed):
            value = copy.deepcopy(failed)
            value.update(assignment_id='b' * 32, session_id='dev-retry-1',
                         state='DEVELOPER_PENDING', provider_type=None, model=None,
                         artifact=None, artifact_sha256=None, usage=None,
                         error_code=None, execution=None)
            return value

        def gate_case(failed, stored, audit):
            completion_record = completion()
            current = {'task_id': '1' * 32, 'record_sha256': 'e' * 64,
                       'task_binding': {'contract_digest': 'f' * 64},
                       'developer': failed, 'completion': completion_record,
                       'start_failures': list(stored), 'dispatch_audit': list(audit)}
            retry = retry_of(failed)
            changes = {'developer': retry}
            if len(stored) < 2:
                changes['start_failures'] = list(stored) + [archive_entry(
                    failed, retry['assignment_id'],
                    record_sha256=current['record_sha256'])]
            expected = {'developer': copy.deepcopy(failed),
                        'completion': copy.deepcopy(completion_record),
                        'd6_unchanged': lambda _source, write_paths=None: True}
            return current, changes, expected

        quota = pure.quota_stop_record()['developer']
        quota_two = pure.quota_stop_record(session_id='quota-session-2')['developer']
        true_failure = pure.failed_developer(assignment_id='3' * 32,
                                             session_id='dev-true')
        table = [
            (quota, [archive_entry(quota, '1' * 32)],
             [audit_entry(assignment_id='1' * 32)], 0),
            (quota_two, [archive_entry(quota, '1' * 32),
                         archive_entry(quota_two, '2' * 32)],
             [audit_entry(assignment_id='1' * 32),
              audit_entry(assignment_id='2' * 32)], 0),
            (status_developer(), [], [audit_entry(
                reason=start_failure.ACCOUNT_SIDE_RETRY_REASON)], 0),
            (true_failure, [archive_entry(true_failure, '1' * 32)],
             [audit_entry(assignment_id='1' * 32)], 1),
            (true_failure, [archive_entry(true_failure, '1' * 32),
                            archive_entry(pure.failed_developer(
                                assignment_id='4' * 32, session_id='dev-two'), '2' * 32)],
             [audit_entry(assignment_id='1' * 32),
              audit_entry(assignment_id='2' * 32)], 2),
        ]
        for failed, stored, audit, count in table:
            with self.subTest(count=count):
                current, changes, expected = gate_case(failed, stored, audit)
                self.assertEqual(cli._start_retry_count(current), count)
                with patch.object(worker_dispatch, 'evaluate', return_value=(
                        worker_dispatch.PolicyDecision(
                            'claude-developer', True, 'OWNER_POLICY_ALLOWED',
                            'a' * 64))):
                    denial = worker_dispatch.authorize_task_store_change(
                        current, changes, expected,
                        d6_unchanged=expected['d6_unchanged'])
                if count >= worker_dispatch.MAX_START_RETRIES_PER_TASK:
                    self.assertIsNotNone(denial)
                    self.assertEqual(denial.dispatch_code, 'WORKER_START_RETRY_LIMIT')
                else:
                    self.assertIsNone(denial)


class AccountSideRetryStartTests(wired.TaskRetryStartTests):
    """The real retry-start command on #3495 child C's stored shape."""

    def quota_failure(self, failed, *, assignment_id, session_id):
        value = copy.deepcopy(failed)
        value.update(
            assignment_id=assignment_id, session_id='dev-' + session_id,
            state='BLOCKED', error_code='CLAUDE_QUOTA_EXHAUSTED',
            changed_files=None, no_changes_diagnosis=None, blocked_reason=None,
            artifact=None, artifact_sha256=None, usage=None,
            progress={'state': 'QUOTA_EXHAUSTED', 'head_sha': wired.HEAD,
                      'changed_files': [], 'unfinished_checks': ['UNKNOWN'],
                      'session_id': session_id},
            execution={'status': 'BLOCKED', 'native_session_id': None,
                       'process_exit_code': 1,
                       'stdout_sha256': wired._sha256('quota stop output'),
                       'elapsed_ms': 1200, 'cleanup_status': 'CONFIRMED',
                       'usage_source': 'UNKNOWN', 'source_bytes': None,
                       'source_file_count': None, 'source_manifest_sha256': None})
        value.pop('claude_failure_evidence', None)
        return value

    def status_failure(self, failed):
        value = copy.deepcopy(failed)
        value.update(
            error_code='CLAUDE_STATUS_FAILED',
            claude_failure_evidence=dict(STATUS_EVIDENCE),
            changed_files=None, no_changes_diagnosis=None, blocked_reason=None,
            artifact=None, artifact_sha256=None, usage=None,
            execution=dict(STATUS_EXECUTION))
        value.pop('progress', None)
        return value

    def _audit(self, retry_id):
        return {'attempt_id': retry_id, 'worker_key': 'claude-developer',
                'action': 'START_RETRY', 'decision': 'ALLOWED',
                'reason_code': 'OWNER_POLICY_ALLOWED',
                'policy_sha256': wired._sha256('account side policy'), 'at': NOW,
                'assignment_id': retry_id, 'source_sha': wired.HEAD,
                'contract_digest': wired.CONTRACT}

    def test_two_archived_quota_stops_and_a_status_failure_admit_the_next_retry(self):
        record = self.started_task()
        quota_one = self.quota_failure(record['developer'], assignment_id='1' * 32,
                                       session_id='quota-session-1')
        quota_two = self.quota_failure(record['developer'], assignment_id='2' * 32,
                                       session_id='quota-session-2')
        archived = [
            archive_entry(quota_one, '3' * 32,
                          record_sha256=wired._sha256('quota archive one')),
            archive_entry(quota_two, '4' * 32,
                          record_sha256=wired._sha256('quota archive two')),
        ]
        audits = [self._audit('3' * 32), self._audit('4' * 32)]
        status_failed = self.status_failure(record['developer'])
        self.store.force(record['task_id'], developer=status_failed,
                         start_failures=archived, dispatch_audit=audits)
        before = self.store.get(record['task_id'])
        self.assertTrue(start_failure.account_side_failure(before['developer']))
        self.assertEqual(cli._start_retry_count(before), 0)

        status, route = self.retry(record['task_id'])

        self.assertEqual(status, 0)
        self.assertEqual(len(route.requests), 1)
        after = self.store.get(record['task_id'])
        self.assertEqual(after['developer']['state'], 'DEVELOPER_RESPONDED')
        # The archive is full of account-side entries: the retry is audited but
        # appends no third entry, so the TaskStore cap is unchanged.
        self.assertEqual(after['start_failures'], archived)
        start = [item for item in after['dispatch_audit']
                 if item['action'] == 'START_RETRY']
        self.assertEqual(start[-1]['decision'], 'ALLOWED')
        self.assertEqual(start[-1]['reason_code'],
                         start_failure.ACCOUNT_SIDE_RETRY_REASON)
        self.assertEqual(start[-1]['assignment_id'],
                         after['developer']['assignment_id'])

    def test_a_fresh_quota_fail_still_refuses_the_account_side_retry(self):
        record = self.started_task()
        status_failed = self.status_failure(record['developer'])
        self.store.force(record['task_id'], developer=status_failed)
        before = self.store.get(record['task_id'])
        with patch.object(cli.worker_availability, 'quota_refusal',
                          return_value='WORKER_QUOTA_FAIL'), \
                self.assertRaises(LLMToolError) as raised:
            self.retry(record['task_id'])
        self.assertIn('WORKER_QUOTA_FAIL', str(raised.exception))
        self.assertIn('the account did not answer', str(raised.exception))
        self.assertEqual(self.store.get(record['task_id']), before)

    def test_a_paused_policy_refusal_says_the_account_did_not_answer(self):
        # #3662 F1: an account-side retry refused by dispatch policy (here the
        # stored empty status failure under PAUSED) still says the account did
        # not answer, and writes nothing.
        record = self.started_task()
        status_failed = self.status_failure(record['developer'])
        self.store.force(record['task_id'], developer=status_failed)
        before = self.store.get(record['task_id'])
        paused = worker_dispatch.PolicyDecision(
            'claude-developer', False, 'OWNER_PAUSED', wired._sha256('paused policy'))
        with patch.object(worker_dispatch, 'evaluate', return_value=paused), \
                self.assertRaises(worker_dispatch.WorkerDispatchDenied) as raised:
            self.retry(record['task_id'])
        self.assertEqual(raised.exception.dispatch_code, 'OWNER_PAUSED')
        self.assertIn('the account did not answer', str(raised.exception))
        self.assertEqual(self.store.get(record['task_id']), before)


def load_tests(loader, tests, pattern):
    # Run only this module's own tests, not the inherited TaskRetryStartTests.
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(AccountSidePredicateTests))
    suite.addTests(loader.loadTestsFromTestCase(StartRetryCountTests))
    for name in loader.getTestCaseNames(AccountSideRetryStartTests):
        if name in AccountSideRetryStartTests.__dict__:
            suite.addTest(AccountSideRetryStartTests(name))
    return suite


if __name__ == '__main__':
    unittest.main()
