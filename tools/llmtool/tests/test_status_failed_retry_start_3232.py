"""#3232/#3242: task retry-start runs again a Claude run that failed before any work.

A repair run the Claude CLI ended at once with an error (for example a 401
expired login) is BLOCKED CLAUDE_STATUS_FAILED. It is not a start failure, a
no-change answer or an unknown outcome, so no command could launch the
repair again. retry-start now admits it when the stored record proves the
run did no work; the live D6 check 6 still applies. record_checks (task
advance and the repair count) is unchanged.

#3840: a login refusal (CLAUDE_AUTH_REFUSED, CLI api_error_status 401 or 403)
is admitted with the same evidence, never uses up a start retry, and is refused
by the worker quota gate until a recovery is recorded. Its temporary TaskStore
lives in a temporary directory; no credential-shaped string is used.
"""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from llmtool import start_failure
from llmtool import task_completion
from llmtool import task_store
from llmtool import worker_availability as wa
from llmtool import worker_availability_quota

import test_start_failure as pure
import test_task_retry_start as wired

EVIDENCE = {'subtype': 'SUCCESS', 'is_error': True, 'num_turns': 1,
            'duration_ms': 3323, 'process_exit_code': 1}
EXECUTION = {'status': 'BLOCKED', 'native_session_id': None, 'process_exit_code': 1,
             'stdout_sha256': 'b' * 64, 'cleanup_status': 'CONFIRMED'}


def status_failed_record(**developer_overrides):
    overrides = {'error_code': 'CLAUDE_STATUS_FAILED', 'claude_failure_evidence': dict(EVIDENCE),
                 'execution': dict(EXECUTION)}
    overrides.update(developer_overrides)
    return pure.start_failure_record(**overrides)


class StatusFailureRetryChecksTests(unittest.TestCase):
    def test_an_empty_status_failure_passes_retry_checks_only(self):
        record = status_failed_record()
        probe = pure.Probe()
        self.assertEqual(start_failure.record_checks(record), start_failure.Verdict(False, 2))
        self.assertEqual(start_failure.retry_checks(record), start_failure.Verdict(True, None))
        self.assertEqual(start_failure.classify(record, probe), start_failure.Verdict(True, None))
        self.assertEqual(probe.calls, [(pure.SOURCE, ['src.py'])])

    def test_zero_turns_is_admitted(self):
        record = status_failed_record(claude_failure_evidence=dict(EVIDENCE, num_turns=0))
        self.assertEqual(start_failure.classify(record, pure.Probe()),
                         start_failure.Verdict(True, None))

    def test_refusals(self):
        cases = {
            'no evidence': ({'claude_failure_evidence': None}, 2),
            'evidence missing': ({'claude_failure_evidence': {}}, 2),
            'not an error': ({'claude_failure_evidence': dict(EVIDENCE, is_error=False)}, 2),
            'two turns': ({'claude_failure_evidence': dict(EVIDENCE, num_turns=2)}, 2),
            'turns not int': ({'claude_failure_evidence': dict(EVIDENCE, num_turns=True)}, 2),
            'no turns': ({'claude_failure_evidence': {'is_error': True}}, 2),
            'usage': ({'usage': {'total_tokens': 10}}, 3),
            'artifact': ({'artifact': 'diff'}, 3),
            'progress': ({'progress': {'state': 'RUNNING'}}, 3),
            'diagnosis': ({'no_changes_diagnosis': {'reason': 'none'}}, 3),
            'changed files': ({'changed_files': ['src.py']}, 3),
            'no execution': ({'execution': None}, 4),
            'session opened': ({'execution': dict(EXECUTION, native_session_id='s' * 36)}, 4),
            'session unknown': ({'execution': {k: v for k, v in EXECUTION.items()
                                               if k != 'native_session_id'}}, 4),
            'run finished': ({'execution': dict(EXECUTION, status='DONE')}, 4),
            'cleanup unknown': ({'execution': dict(EXECUTION, cleanup_status='UNKNOWN')}, 4),
        }
        for name, (change, check) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(start_failure.classify(status_failed_record(**change),
                                                        pure.Probe()),
                                 start_failure.Verdict(False, check))

    def test_later_step_result_and_dirty_d6_refuse(self):
        record = dict(status_failed_record(), review_repair_claims=[{'state': 'DISPATCHED'}])
        self.assertEqual(start_failure.classify(record, pure.Probe()),
                         start_failure.Verdict(False, 5))
        record = status_failed_record()
        record['completion']['evidence']['result_head'] = 'd' * 40
        self.assertEqual(start_failure.classify(record, pure.Probe()),
                         start_failure.Verdict(False, 5))
        self.assertEqual(start_failure.classify(status_failed_record(), pure.Probe(result=False)),
                         start_failure.Verdict(False, 6))

    def test_other_post_spawn_codes_with_the_same_evidence_stay_refused(self):
        for code in sorted(start_failure.NEVER_START_FAILURE_CODES - {
                'CLAUDE_STATUS_FAILED', 'CLAUDE_QUOTA_EXHAUSTED'}):
            with self.subTest(code=code):
                self.assertEqual(start_failure.classify(status_failed_record(error_code=code),
                                                        pure.Probe()),
                                 start_failure.Verdict(False, 2))


class StatusFailureRetryStartTests(wired.TaskRetryStartTests):
    """The real retry-start command on a Task whose run ended CLAUDE_STATUS_FAILED."""

    def status_failed(self, record, **extra):
        failed = dict(record['developer'], error_code='CLAUDE_STATUS_FAILED',
                      claude_failure_evidence=dict(EVIDENCE),
                      execution={
                          'status': 'BLOCKED', 'native_session_id': None,
                          'process_exit_code': 1,
                          'stdout_sha256': wired._sha256('status failure output'),
                          'elapsed_ms': 21805, 'cleanup_status': 'CONFIRMED',
                          'usage_source': 'UNKNOWN', 'source_bytes': None,
                          'source_file_count': None, 'source_manifest_sha256': None})
        failed.update(extra)
        self.store.force(record['task_id'], developer=failed)
        return self.store.get(record['task_id'])

    def test_status_failure_with_no_work_is_retried(self):
        record = self.status_failed(self.started_task())
        ids_before = self.store.task_ids()
        status, _route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        self.assert_retried(self.store.get(record['task_id']), record['developer'],
                            record['completion'])
        self.assertEqual(self.store.task_ids(), ids_before)

    def test_status_failure_after_two_turns_refuses_check_2(self):
        record = self.status_failed(self.started_task(),
                                    claude_failure_evidence=dict(EVIDENCE, num_turns=2))
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 2', str(error))

    def test_status_failure_on_a_dirty_d6_refuses_check_6(self):
        record = self.status_failed(self.started_task())
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE',
                                    probe=lambda source_sha, write_paths=None: False)
        self.assertIn('check 6', str(error))


AUTH = 'CLAUDE_AUTH_REFUSED'


class AuthRefusalRetryChecksTests(unittest.TestCase):
    """#3840: a login refusal is retried like an empty status failure."""

    def test_an_empty_auth_refusal_passes_retry_checks_only(self):
        record = status_failed_record(error_code=AUTH)
        self.assertEqual(start_failure.record_checks(record), start_failure.Verdict(False, 2))
        self.assertEqual(start_failure.retry_checks(record), start_failure.Verdict(True, None))
        self.assertEqual(start_failure.classify(record, pure.Probe()),
                         start_failure.Verdict(True, None))
        self.assertTrue(start_failure.is_account_side_failure(record['developer']))

    def test_auth_refusal_refusals_match_the_status_failure(self):
        cases = {
            'two turns': ({'claude_failure_evidence': dict(EVIDENCE, num_turns=2)}, 2),
            'not an error': ({'claude_failure_evidence': dict(EVIDENCE, is_error=False)}, 2),
            'usage': ({'usage': {'total_tokens': 10}}, 3),
            'session opened': ({'execution': dict(EXECUTION, native_session_id='s' * 36)}, 4),
        }
        for name, (change, check) in cases.items():
            with self.subTest(case=name):
                record = status_failed_record(error_code=AUTH, **change)
                self.assertEqual(start_failure.classify(record, pure.Probe()),
                                 start_failure.Verdict(False, check))
                self.assertFalse(start_failure.is_account_side_failure(record['developer']))


class _AvailabilityGateStore(wired.GateStore):
    """GateStore whose quota gate reads a real TaskStore's worker observations."""

    def __init__(self, availability):
        super().__init__()
        self.availability = availability

    def get_worker_observations(self):
        return self.availability.get_worker_observations()


class AuthRefusalRetryStartTests(StatusFailureRetryStartTests):
    """#3840: the real retry-start command on a Task whose run ended CLAUDE_AUTH_REFUSED."""

    def test_auth_refusal_is_retried_without_using_up_an_attempt(self):
        record = self.status_failed(self.started_task(), error_code=AUTH)
        status, _route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        after = self.store.get(record['task_id'])
        self.assert_retried(after, record['developer'], record['completion'])
        start = [item for item in after['dispatch_audit'] if item['action'] == 'START_RETRY']
        self.assertEqual(start[-1]['reason_code'], start_failure.ACCOUNT_SIDE_RETRY_REASON_CODE)
        self.assertEqual(wired.cli._start_retry_count(after), 0)

    def test_a_true_start_failure_still_uses_up_an_attempt(self):
        record = self.started_task()
        status, _route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        self.assertEqual(wired.cli._start_retry_count(self.store.get(record['task_id'])), 1)

    def test_auth_hold_refuses_the_retry_until_a_recovery_is_recorded(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve() / 'tasks'
        os.mkdir(root, 0o700)
        availability = task_store.TaskStore(root)
        self.store = _AvailabilityGateStore(availability)
        record = self.status_failed(self.started_task(), error_code=AUTH)
        now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)
        self.assertEqual(wa.observe(availability, record, now=now - timedelta(minutes=40)),
                         wa.QUOTA_EXHAUSTED)
        slug = 'davidcatcat/davidcattoolsproject'
        relay = f'https://github.com/{slug}/issues/3840#issuecomment-6894474079'
        created = wa._stamp(now - timedelta(minutes=2))
        comment = {'html_url': relay, 'created_at': created, 'updated_at': created,
                   'issue_url': f'https://api.github.com/repos/{slug}/issues/3840',
                   'body': wa._OWNER_RECOVERY_MARKER + '\nclaude-developer'}
        # The setUp stub of the quota gate is replaced by the real one here.
        with mock.patch.object(wired.cli.worker_availability, 'quota_refusal',
                               worker_availability_quota.quota_refusal):
            # Past the 30-minute quota window the hold still refuses before launch.
            error = self.assert_refused(record['task_id'], wa.REFUSAL_CODE)
            self.assertIn('the account did not answer', str(error))
            with mock.patch.object(task_completion, '_trusted_slug', return_value=slug):
                wa.record_owner_recovery(availability, 'claude-developer', relay, now=now,
                                         github_get=mock.Mock(return_value=comment))
            status, _route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        after = self.store.get(record['task_id'])
        self.assert_retried(after, record['developer'], record['completion'])
        self.assertEqual(wired.cli._start_retry_count(after), 0)


def load_tests(loader, tests, pattern):
    # Run only this module's own tests, not the inherited TaskRetryStartTests ones.
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(StatusFailureRetryChecksTests))
    suite.addTests(loader.loadTestsFromTestCase(AuthRefusalRetryChecksTests))
    for case in (StatusFailureRetryStartTests, AuthRefusalRetryStartTests):
        for name in loader.getTestCaseNames(case):
            if name in case.__dict__:
                suite.addTest(case(name))
    return suite


if __name__ == '__main__':
    unittest.main()
