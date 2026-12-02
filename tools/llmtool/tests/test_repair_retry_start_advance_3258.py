"""#3258: advance sends every retry-start repair to the retry-start step.

A no-change quota stop (#3238) and a no-work status failure (#3248) pass the
same start_failure.retry_checks as a start failure, so `task retry-start` runs
them again. Before this, advance derived them as UNKNOWN and stopped at
REPAIR_OUTCOME_UNKNOWN, which names no command. Only advance's reading
broadens; the shared derive_repair_state and every other caller keep their
narrower start-failure reading.
"""
import unittest
from unittest.mock import patch

from llmtool import start_failure, task_advance

import test_task_advance as advance_fixture

HEAD = advance_fixture.HEAD
REPAIR_TASK = '3' * 32
SOURCE = 'a' * 40
SESSION = 'synthetic-session-0001'


def setUpModule():
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()


def _developer(**changes):
    developer = {
        'state': 'BLOCKED', 'provider_profile': 'claude',
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'artifact': None, 'artifact_sha256': None, 'usage': None,
        'source_sha': SOURCE,
        'execution': {'status': 'BLOCKED', 'native_session_id': None,
                      'cleanup_status': 'CONFIRMED'},
    }
    developer.update(changes)
    return developer


def _record(developer):
    return {
        'task_id': REPAIR_TASK, 'state': 'PM_RESPONDED', 'developer': developer,
        'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_EXECUTOR',
                       'evidence': {'result_head': None}},
        'completion_events': [], 'review_repair_claims': [],
    }


def quota_stop_record():
    """A quota-stopped run whose recorded progress proves it changed nothing."""
    return _record(_developer(
        error_code='CLAUDE_QUOTA_EXHAUSTED',
        progress={'state': 'QUOTA_EXHAUSTED', 'head_sha': SOURCE,
                  'changed_files': [], 'unfinished_checks': ['test_repair'],
                  'session_id': SESSION},
        execution={'status': 'BLOCKED', 'native_session_id': SESSION,
                   'cleanup_status': 'CONFIRMED'}))


def status_failure_record(turns=1):
    """A status failure whose record proves the CLI ended after at most one turn."""
    return _record(_developer(
        error_code='CLAUDE_STATUS_FAILED',
        claude_failure_evidence={'is_error': True, 'num_turns': turns}))


def start_failure_record():
    return advance_fixture.start_failed_repair_record()


class RetryStartRepairStateTests(unittest.TestCase):
    def test_quota_stop_passes_retry_checks_only(self):
        record = quota_stop_record()
        self.assertEqual(start_failure.record_checks(record),
                         start_failure.Verdict(False, 2))
        self.assertEqual(start_failure.retry_checks(record),
                         start_failure.Verdict(True, None))

    def test_no_work_status_failure_passes_retry_checks_only(self):
        record = status_failure_record()
        self.assertEqual(start_failure.record_checks(record),
                         start_failure.Verdict(False, 2))
        self.assertEqual(start_failure.retry_checks(record),
                         start_failure.Verdict(True, None))

    def test_two_turn_status_failure_is_not_retry_start(self):
        record = status_failure_record(turns=2)
        self.assertEqual(start_failure.retry_checks(record),
                         start_failure.Verdict(False, 2))

    def test_start_failure_stays_a_start_failure(self):
        record = start_failure_record()
        self.assertEqual(start_failure.record_checks(record),
                         start_failure.Verdict(True, None))
        self.assertEqual(start_failure.retry_checks(record),
                         start_failure.Verdict(True, None))

    def test_advance_reads_retry_checks_but_the_shared_reading_does_not(self):
        cases = {
            'quota stop': (quota_stop_record(), 'START_FAILED'),
            'no-work status failure': (status_failure_record(), 'START_FAILED'),
            'two-turn status failure': (status_failure_record(turns=2), 'UNKNOWN'),
            'start failure': (start_failure_record(), 'START_FAILED'),
        }
        for name, (record, state) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(task_advance.derive_advance_repair_state(record), state)
                # Other callers and the repair count keep this narrower reading.
                self.assertEqual(
                    task_advance.derive_repair_state(record),
                    'START_FAILED' if name == 'start failure' else 'UNKNOWN')


class AdvanceRetryStartStepTests(unittest.TestCase):
    def _advance(self, repair):
        record = advance_fixture.base_record(
            review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                    'state': 'DISPATCHED'}],
            review_repair_claims=[{'head_sha': HEAD, 'state': 'DISPATCHED',
                                   'repair_task_id': REPAIR_TASK}])
        writes = []

        class Store:
            def get(self, task_id):
                return repair if task_id == REPAIR_TASK else record

            def compare_and_update(self, *args, **kwargs):
                writes.append((args, kwargs))

        with patch.object(task_advance, '_d6_snapshot',
                          return_value=advance_fixture.d6()), \
             patch.object(task_advance, '_pr_snapshot',
                          return_value=advance_fixture.PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_FAIL', 'findings_count': 1}]):
            result = task_advance.advance(
                task_id=record['task_id'], store=Store(), pr_number=17,
                github_get=lambda _path: [],
                repair_review_call=lambda **_kwargs: self.fail('no repair may start'),
                dispatch_review_call=lambda **_kwargs: self.fail('no review may start'))
        self.assertEqual(writes, [])
        return result

    def test_quota_stop_stops_at_retry_start(self):
        result = self._advance(quota_stop_record())
        self.assertEqual(result['step'], 'DEVELOPER_START_FAILED')
        self.assertEqual(result['codes'], ['DEVELOPER_START_FAILED'])
        self.assertEqual(result['result'], {'repair_task_id': REPAIR_TASK})

    def test_no_work_status_failure_stops_at_retry_start(self):
        result = self._advance(status_failure_record())
        self.assertEqual(result['step'], 'DEVELOPER_START_FAILED')
        self.assertEqual(result['codes'], ['DEVELOPER_START_FAILED'])
        self.assertEqual(result['result'], {'repair_task_id': REPAIR_TASK})

    def test_two_turn_status_failure_keeps_the_unknown_stop(self):
        result = self._advance(status_failure_record(turns=2))
        self.assertEqual(result['step'], 'REPAIR_OUTCOME_UNKNOWN')
        self.assertEqual(result['codes'],
                         ['REPAIR_OUTCOME_UNKNOWN', 'REPAIR_NOT_LAUNCHED_OR_STATE_CHANGED'])

    def test_start_failure_step_is_unchanged(self):
        result = self._advance(start_failure_record())
        self.assertEqual(result['step'], 'DEVELOPER_START_FAILED')
        self.assertEqual(result['codes'], ['DEVELOPER_START_FAILED'])
        self.assertEqual(result['result'], {'repair_task_id': REPAIR_TASK})


if __name__ == '__main__':
    unittest.main()
