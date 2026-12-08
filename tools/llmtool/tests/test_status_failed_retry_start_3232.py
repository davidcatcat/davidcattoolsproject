"""#3232/#3242: task retry-start runs again a Claude run that failed before any work.

A repair run the Claude CLI ended at once with an error is BLOCKED
CLAUDE_STATUS_FAILED (since #3840 a 401 or 403 login refusal is
CLAUDE_AUTH_FAILED instead, admitted the same way). It is not a start failure, a
no-change answer or an unknown outcome, so no command could launch the
repair again. retry-start now admits it when the stored record proves the
run did no work; the live D6 check 6 still applies. record_checks (task
advance and the repair count) is unchanged.
"""
import unittest

from llmtool import start_failure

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
        # #3840: CLAUDE_AUTH_FAILED is admitted with the same evidence
        # (test_claude_auth_refusal_3840), so it is not in this list.
        for code in sorted(start_failure.NEVER_START_FAILURE_CODES - {
                'CLAUDE_STATUS_FAILED', 'CLAUDE_AUTH_FAILED', 'CLAUDE_QUOTA_EXHAUSTED'}):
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


def load_tests(loader, tests, pattern):
    # Run only this module's own tests, not the inherited TaskRetryStartTests ones.
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(StatusFailureRetryChecksTests))
    for name in loader.getTestCaseNames(StatusFailureRetryStartTests):
        if name in StatusFailureRetryStartTests.__dict__:
            suite.addTest(StatusFailureRetryStartTests(name))
    return suite


if __name__ == '__main__':
    unittest.main()
