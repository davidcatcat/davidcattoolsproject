"""#4088: admit a Claude remote no-free-place start to task retry-start.

A run whose chosen host had no free place ended before anything was launched
there and was recorded as DEVELOPER_UNAVAILABLE with REMOTE_HOST_BUSY or
REMOTE_HOST_HELD. Only that exact no-run shape is retried; every other code and
every sign that something ran stays refused. All text is plain prose with no
credential-shaped strings (Owner #763 A).
"""

import unittest

from llmtool import start_failure

SOURCE = 'a' * 40
ASSIGNMENT = '3' * 32
RETRY_ASSIGNMENT = '4' * 32
D6_HEAD = 'c' * 40
PM_SESSION = 'pm-start-retry'


def remote_developer(**overrides):
    developer = {
        'assignment_id': ASSIGNMENT, 'selection_source': 'PM',
        'state': 'DEVELOPER_UNAVAILABLE', 'provider_profile': 'claude',
        'provider_type': 'claude-cli', 'model': 'claude-test-1',
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'session_id': 'dev-remote-first', 'source_sha': SOURCE,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': ['src.py'], 'write_paths': ['src.py'],
        'acceptance': ['the focused test passes'],
        'egress_basis': 'Plain project text.',
        'artifact': None, 'artifact_sha256': None, 'usage': None,
        'error_code': 'REMOTE_HOST_BUSY', 'execution': None,
        'owner_assignment_ref': None, 'executor_task_id': 'executor-remote',
    }
    developer.update(overrides)
    return developer


def remote_record(**overrides):
    return {
        'task_id': '1' * 32,
        'developer': remote_developer(**overrides),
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


class RemoteNoFreePlaceRetryTests(unittest.TestCase):
    def test_both_no_free_place_codes_are_admitted(self):
        for code in ('REMOTE_HOST_BUSY', 'REMOTE_HOST_HELD'):
            with self.subTest(code=code):
                record = remote_record(error_code=code)
                # The record-only check advance and the repair count read is unchanged.
                self.assertEqual(start_failure.record_checks(record),
                                 start_failure.Verdict(False, 1))
                self.assertEqual(start_failure.retry_checks(record),
                                 start_failure.Verdict(True, None))
                probe = Probe()
                self.assertEqual(start_failure.classify(record, probe),
                                 start_failure.Verdict(True, None))
                self.assertEqual(probe.calls, [(SOURCE, ['src.py'])])
        self.assertEqual(start_failure.START_FAILURE_CODES, frozenset((
            'CLAUDE_PROFILE_INVALID', 'CLAUDE_ENV_INVALID',
            'CLAUDE_REQUEST_INVALID', 'CLAUDE_CONFIG_INVALID',
            'CLAUDE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT')))

    def test_other_code_is_refused_as_on_main(self):
        for code in ('REMOTE_HOST_UNKNOWN', 'CLAUDE_CONFIG_INVALID',
                     'ENV_BOOTSTRAP_FAILED', None):
            with self.subTest(code=code):
                record = remote_record(error_code=code)
                self.assertEqual(start_failure.record_checks(record),
                                 start_failure.Verdict(False, 1))
                self.assertEqual(start_failure.retry_checks(record),
                                 start_failure.Verdict(False, 1))
                probe = Probe()
                self.assertEqual(start_failure.classify(record, probe),
                                 start_failure.Verdict(False, 1))
                self.assertEqual(probe.calls, [])

    def test_a_sign_that_something_ran_is_refused(self):
        cases = {
            'usage': ({'usage': {'prompt_tokens': 1, 'completion_tokens': 1,
                                 'total_tokens': 2}}, 3),
            'artifact': ({'artifact': 'diff --git a/src.py b/src.py'}, 3),
            'changed files': ({'changed_files': ['src.py']}, 3),
            'progress': ({'progress': None}, 3),
            'native session': ({'execution': {
                'status': 'BLOCKED', 'native_session_id': 'native-session-1',
                'process_exit_code': None, 'stdout_sha256': None,
                'cleanup_status': 'CONFIRMED'}}, 4),
            'process exit': ({'execution': {
                'status': 'BLOCKED', 'native_session_id': None,
                'process_exit_code': 1, 'stdout_sha256': None,
                'cleanup_status': 'CONFIRMED'}}, 4),
        }
        for name, (change, check) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(start_failure.retry_checks(remote_record(**change)),
                                 start_failure.Verdict(False, check))
        record = remote_record()
        record['completion']['evidence']['result_head'] = 'd' * 40
        self.assertEqual(start_failure.retry_checks(record),
                         start_failure.Verdict(False, 5))
        record = dict(remote_record(), review_repair_claims=[{'pr': 1}])
        self.assertEqual(start_failure.retry_checks(record),
                         start_failure.Verdict(False, 5))

    def test_the_shared_archive_definition_admits_only_these_two_codes(self):
        for code in ('REMOTE_HOST_BUSY', 'REMOTE_HOST_HELD'):
            with self.subTest(code=code):
                developer = remote_developer(error_code=code)
                self.assertTrue(start_failure.is_remote_no_free_place_start(developer))
                self.assertTrue(start_failure.valid_archive_state(developer))
        refused = (
            {'error_code': 'REMOTE_HOST_UNKNOWN'},
            {'provider_profile': 'agy'},
            {'backend_session_semantics': 'NO_NATIVE_SESSION_ID_EXPOSED'},
        )
        for change in refused:
            with self.subTest(change=change):
                developer = remote_developer(**change)
                self.assertFalse(start_failure.is_remote_no_free_place_start(developer))
                self.assertFalse(start_failure.valid_archive_state(developer))

    def test_an_admitted_retry_counts_toward_the_start_limit(self):
        archived = {
            'failed_developer': remote_developer(),
            'record_sha256': 'a' * 64,
            'retry_assignment_id': RETRY_ASSIGNMENT,
            'd6_head': D6_HEAD,
            'retried_at': '2026-11-17T00:00:00Z',
            'pm_session_id': PM_SESSION,
        }
        record = {
            'task_id': '1' * 32,
            'developer': remote_developer(
                assignment_id=RETRY_ASSIGNMENT, session_id='dev-remote-second'),
            'start_failures': [archived],
            'dispatch_audit': [],
        }
        # The same limit worker_dispatch.MAX_START_RETRIES_PER_TASK uses.
        self.assertEqual(start_failure.count_true_start_retries(record, limit=2), 1)


if __name__ == '__main__':
    unittest.main()
