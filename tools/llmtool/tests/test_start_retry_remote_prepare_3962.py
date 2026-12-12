"""#3962: admit a Claude remote preparation stop to task retry-start.

A run sent to a remote host can end in the host's preparation of the run
directory, before anything is launched there (for example the host cannot
provide the commit). The record reads DEVELOPER_UNAVAILABLE with the
preparation step's own code, the unchanged-D6 cause and no result, usage or
execution. Only that exact no-run shape is retried; every other code, cause or
sign that something ran stays refused. All text is plain prose with no
credential-shaped strings (Owner #763 A).
"""

import unittest
from unittest.mock import patch

from llmtool import start_failure
from llmtool import task_advance
from llmtool import task_submission_cli as cli

import test_task_advance as advance_fixture

SOURCE = 'a' * 40
ASSIGNMENT = '3' * 32
RETRY_ASSIGNMENT = '4' * 32
D6_HEAD = 'c' * 40
PM_SESSION = 'pm-start-retry'
CAUSE = 'REMOTE_D6_UNCHANGED'


def setUpModule():
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()


def prepare_developer(**overrides):
    developer = {
        'assignment_id': ASSIGNMENT, 'selection_source': 'PM',
        'state': 'DEVELOPER_UNAVAILABLE', 'provider_profile': 'claude',
        'provider_type': 'claude-cli', 'model': 'claude-test-1',
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'session_id': 'dev-remote-prepare', 'source_sha': SOURCE,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': ['src.py'], 'write_paths': ['src.py'],
        'acceptance': ['the focused test passes'],
        'egress_basis': 'Plain project text.',
        'artifact': None, 'artifact_sha256': None, 'usage': None,
        'error_code': 'COMMIT_UNAVAILABLE', 'error_cause': CAUSE,
        'execution': None, 'owner_assignment_ref': None,
        'executor_task_id': 'executor-remote',
    }
    developer.update(overrides)
    return developer


def prepare_record(**overrides):
    return {
        'task_id': '1' * 32,
        'developer': prepare_developer(**overrides),
        'completion': {'state': 'WAITING_EXECUTOR',
                       'executor_task_id': 'executor-remote',
                       'evidence': {'source_sha': SOURCE, 'result_head': None}},
    }


class Probe:
    """An injected d6_unchanged probe that records its calls."""

    def __init__(self, result=True):
        self.result = result
        self.calls = []

    def __call__(self, source_sha, write_paths=None):
        self.calls.append((source_sha, write_paths))
        return self.result


class RemotePrepareRetryTests(unittest.TestCase):
    def test_the_preparation_stop_is_admitted(self):
        # The cause the delegate writes is the retry check's own shared value.
        self.assertEqual(start_failure.REMOTE_PREPARE_D6_UNCHANGED, CAUSE)
        self.assertEqual(cli.CLAUDE_REMOTE_D6_UNCHANGED, CAUSE)
        for code in ('COMMIT_UNAVAILABLE', 'PREPARE_FAILED'):
            with self.subTest(code=code):
                record = prepare_record(error_code=code)
                # The record-only check advance and the repair count read is unchanged.
                self.assertEqual(start_failure.record_checks(record),
                                 start_failure.Verdict(False, 1))
                self.assertEqual(start_failure.retry_checks(record),
                                 start_failure.Verdict(True, None))
                probe = Probe()
                self.assertEqual(start_failure.classify(record, probe),
                                 start_failure.Verdict(True, None))
                self.assertEqual(probe.calls, [(SOURCE, ['src.py'])])

    def test_every_preparation_code_is_admitted(self):
        self.assertIn('COMMIT_UNAVAILABLE', start_failure.REMOTE_PREPARE_CODES)
        self.assertIn('PREPARE_FAILED', start_failure.REMOTE_PREPARE_CODES)
        for code in sorted(start_failure.REMOTE_PREPARE_CODES):
            with self.subTest(code=code):
                developer = prepare_developer(error_code=code)
                self.assertTrue(start_failure.is_remote_prepare_start(developer))
                self.assertTrue(start_failure.valid_archive_state(developer))
                self.assertEqual(start_failure.retry_checks(prepare_record(error_code=code)),
                                 start_failure.Verdict(True, None))

    def test_a_missing_account_on_the_host_entry_is_admitted(self):
        # The role's account has no folder on the host entry: refused on the
        # Mac before any call to the host, so nothing ran and it is retried.
        self.assertIn('REMOTE_ACCOUNT_MISSING', start_failure.REMOTE_PREPARE_CODES)
        record = prepare_record(error_code='REMOTE_ACCOUNT_MISSING')
        self.assertTrue(start_failure.is_remote_prepare_start(record['developer']))
        self.assertEqual(start_failure.retry_checks(record),
                         start_failure.Verdict(True, None))

    def test_a_code_that_is_not_the_preparation_steps_is_refused(self):
        for code in ('REMOTE_SANDBOX_UNAVAILABLE', 'REMOTE_REMOVAL_UNCONFIRMED',
                     'REMOTE_HOST_ENTRY_INVALID', 'CLAUDE_CONFIG_INVALID', None):
            with self.subTest(code=code):
                developer = prepare_developer(error_code=code)
                self.assertFalse(start_failure.is_remote_prepare_start(developer))
                self.assertFalse(start_failure.valid_archive_state(developer))
                record = prepare_record(error_code=code)
                self.assertEqual(start_failure.record_checks(record),
                                 start_failure.Verdict(False, 1))
                self.assertEqual(start_failure.retry_checks(record),
                                 start_failure.Verdict(False, 1))
                probe = Probe()
                self.assertEqual(start_failure.classify(record, probe),
                                 start_failure.Verdict(False, 1))
                self.assertEqual(probe.calls, [])

    def test_a_cause_that_is_not_the_unchanged_d6_is_refused(self):
        for cause in ('REMOTE_D6_CHECK_UNKNOWN', 'REMOTE_D6_CHECK_PASSED',
                      'CLAUDE_D6_BINDING_CHANGED', 'CLAUDE_WRITE_SCOPE_VIOLATION'):
            with self.subTest(cause=cause):
                record = prepare_record(error_cause=cause)
                self.assertFalse(start_failure.is_remote_prepare_start(
                    record['developer']))
                self.assertFalse(start_failure.valid_archive_state(record['developer']))
                self.assertEqual(start_failure.retry_checks(record),
                                 start_failure.Verdict(False, 1))
        record = prepare_record()
        del record['developer']['error_cause']
        self.assertFalse(start_failure.is_remote_prepare_start(record['developer']))
        self.assertEqual(start_failure.retry_checks(record),
                         start_failure.Verdict(False, 1))

    def test_a_sign_that_something_ran_is_refused(self):
        cases = {
            'usage': ({'usage': {'prompt_tokens': 1, 'completion_tokens': 1,
                                 'total_tokens': 2}}, 3),
            'artifact': ({'artifact': 'diff --git a/src.py b/src.py'}, 3),
            'changed files': ({'changed_files': ['src.py']}, 3),
            'progress': ({'progress': None}, 3),
            'execution': ({'execution': {
                'status': 'BLOCKED', 'native_session_id': None,
                'process_exit_code': None, 'stdout_sha256': None,
                'cleanup_status': 'CONFIRMED'}}, 1),
            'native session': ({'execution': {
                'status': 'BLOCKED', 'native_session_id': 'native-session-1',
                'process_exit_code': None, 'stdout_sha256': None,
                'cleanup_status': 'CONFIRMED'}}, 1),
            'process exit': ({'execution': {
                'status': 'BLOCKED', 'native_session_id': None,
                'process_exit_code': 1, 'stdout_sha256': None,
                'cleanup_status': 'CONFIRMED'}}, 1),
        }
        for name, (change, check) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(start_failure.retry_checks(prepare_record(**change)),
                                 start_failure.Verdict(False, check))
        record = prepare_record()
        record['completion']['evidence']['result_head'] = 'd' * 40
        self.assertEqual(start_failure.retry_checks(record),
                         start_failure.Verdict(False, 5))
        record = dict(prepare_record(), review_repair_claims=[{'pr': 1}])
        self.assertEqual(start_failure.retry_checks(record),
                         start_failure.Verdict(False, 5))

    def test_a_changed_d6_is_refused_by_check_6(self):
        probe = Probe(result=False)
        self.assertEqual(start_failure.classify(prepare_record(), probe),
                         start_failure.Verdict(False, 6))
        self.assertEqual(probe.calls, [(SOURCE, ['src.py'])])

        def raising(source_sha, write_paths=None):
            raise RuntimeError('probe failed')

        self.assertEqual(start_failure.classify(prepare_record(), raising),
                         start_failure.Verdict(False, 6))

    def test_task_advance_and_the_repair_count_keep_their_reading(self):
        record = prepare_record()
        self.assertEqual(start_failure.record_checks(record),
                         start_failure.Verdict(False, 1))
        self.assertFalse(start_failure.is_account_side_failure(record['developer']))
        archived = {
            'failed_developer': prepare_developer(),
            'record_sha256': 'a' * 64,
            'retry_assignment_id': RETRY_ASSIGNMENT,
            'd6_head': D6_HEAD,
            'retried_at': '2026-11-17T00:00:00Z',
            'pm_session_id': PM_SESSION,
        }
        record = {
            'task_id': '1' * 32,
            'developer': prepare_developer(
                assignment_id=RETRY_ASSIGNMENT, session_id='dev-remote-second'),
            'start_failures': [archived],
            'dispatch_audit': [],
        }
        # The same limit worker_dispatch.MAX_START_RETRIES_PER_TASK uses.
        self.assertEqual(start_failure.count_true_start_retries(record, limit=2), 1)


class RemotePrepareAdvanceTests(unittest.TestCase):
    """#3962/#3258: task advance reads this stop as task retry-start does."""

    def _repair_record(self):
        record = prepare_record()
        # A repair Task is its own record: its id must differ from the root
        # Task's, or the test store returns this record for the root read too.
        record.update(task_id='3' * 32, state='PM_RESPONDED', completion_events=[],
                      review_repair_claims=[])
        return record

    def test_the_shared_start_failure_reading_still_refuses_it(self):
        record = self._repair_record()
        # Task advance's own start-failure check and the repair count keep the
        # narrower reading: only task retry-start admits this stop (#3258).
        self.assertEqual(start_failure.record_checks(record),
                         start_failure.Verdict(False, 1))
        self.assertEqual(start_failure.retry_checks(record),
                         start_failure.Verdict(True, None))
        self.assertEqual(start_failure.is_account_side_failure(record['developer']),
                         False)
        # As on main, any DEVELOPER_UNAVAILABLE record derives UNAVAILABLE in
        # the shared reader; advance's own retry-start reading derives START_FAILED.
        self.assertEqual(task_advance.derive_repair_state(record), 'UNAVAILABLE')
        self.assertEqual(task_advance.derive_advance_repair_state(record),
                         'START_FAILED')

    def test_advance_stops_at_the_start_failed_step_without_a_repair_claim(self):
        repair = self._repair_record()
        root = advance_fixture.base_record(
            review_dispatch_claim=[{'pr': 17, 'head_sha': advance_fixture.HEAD,
                                    'version': 1, 'state': 'DISPATCHED'}],
            review_repair_claims=[{'head_sha': advance_fixture.HEAD,
                                   'state': 'DISPATCHED',
                                   'repair_task_id': repair['task_id']}])
        writes = []

        class Store:
            def get(self, task_id):
                return repair if task_id == repair['task_id'] else root

            def compare_and_update(self, *args, **kwargs):
                writes.append((args, kwargs))

        with patch.object(task_advance, '_d6_snapshot',
                          return_value=advance_fixture.d6()), \
             patch.object(task_advance, '_pr_snapshot',
                          return_value=advance_fixture.PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': advance_fixture.HEAD,
                 'version': 1, 'outcome': 'REVIEW_FAIL', 'findings_count': 1}]):
            result = task_advance.advance(
                task_id=root['task_id'], store=Store(), pr_number=17,
                github_get=lambda _path: [],
                repair_review_call=lambda **_kwargs: self.fail('no repair may start'),
                dispatch_review_call=lambda **_kwargs: self.fail('no review may start'))
        self.assertEqual(writes, [])
        self.assertEqual(result['step'], 'DEVELOPER_START_FAILED')
        self.assertEqual(result['codes'], ['DEVELOPER_START_FAILED'])
        self.assertEqual(result['result'], {'repair_task_id': repair['task_id']})


if __name__ == '__main__':
    unittest.main()
