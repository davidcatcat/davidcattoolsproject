"""#3887: an AGY repair stopped by quota before any change keeps a retry path.

A quota exhaustion can stop an AGY repair before it changes anything: BLOCKED
with AGY_QUOTA_EXHAUSTED, a confirmed cleanup and the complete no-change quota
progress record (head equal to the source, no changed files), with the D6 clean
at the claim head. Such a record must read as the same retryable no-change
quota stop a Claude repair has (#3258), so task retry-start may retry it after
the AGY quota recovers and a later advance continues the repair.

What runs for real: start_failure.agy_retry_checks / agy_retry_classify /
agy_classify (the dispatch gate's classifier), task_advance.derive_repair_state /
derive_advance_repair_state and advance's repair decision, run_task_retry_start,
and worker_dispatch.authorize_task_store_change. What is injected: the route
delegate and TaskStore writes (the command's own checks run), the quota read and
the D6 probe. No production check is disabled.

Test data (Owner #763 A): plain prose and commit digests of fixed prose only.
No credential-shaped strings.
"""

import copy
import unittest
from argparse import Namespace
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

from llmtool import start_failure, task_advance, worker_dispatch
from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError

import test_task_advance as advance_fixture


HEAD = advance_fixture.HEAD
SOURCE = HEAD
REPAIR_TASK = '3' * 32
SESSION = 'synthetic-session-0001'


def setUpModule():
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()


def _quota_developer(**changes):
    developer = {
        'state': 'BLOCKED', 'provider_profile': 'agy',
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'artifact': None, 'artifact_sha256': None, 'usage': None,
        'source_sha': SOURCE, 'error_code': 'AGY_QUOTA_EXHAUSTED',
        'acceptance': ['The note exists.'],
        'progress': {'state': 'QUOTA_EXHAUSTED', 'head_sha': SOURCE,
                     'changed_files': [], 'unfinished_checks': ['test_repair'],
                     'session_id': SESSION},
        'execution': {'status': 'BLOCKED', 'native_session_id': SESSION,
                      'cleanup_status': 'CONFIRMED'},
    }
    developer.update(changes)
    return developer


def _record(developer, **changes):
    record = {
        'task_id': REPAIR_TASK, 'state': 'PM_RESPONDED', 'developer': developer,
        'pm_assignment': {'route': 'agy', 'risk': 'LOW',
                          'goal': 'Write the note.', 'acceptance': ['The note exists.']},
        'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_EXECUTOR',
                       'evidence': {'result_head': None}},
        'completion_events': [], 'review_repair_claims': [],
    }
    record.update(changes)
    return record


def _d6(head=SOURCE, **changes):
    d6 = {'dirty': False, 'state': 'CLEAN', 'result_head': head,
          'recorded_result_head': head}
    d6.update(changes)
    return d6


def _archive_entry(failed, retry_id):
    return {
        'failed_developer': failed, 'record_sha256': 'a' * 64,
        'retry_assignment_id': retry_id, 'd6_head': SOURCE,
        'retried_at': '2026-12-08T00:00:00Z',
        'pm_session_id': 'pm-agy-quota-fixture',
    }


def _audit_entry(assignment_id):
    return {
        'attempt_id': 'f' * 32, 'worker_key': 'agy', 'action': 'START_RETRY',
        'decision': 'ALLOWED',
        'reason_code': start_failure.ACCOUNT_SIDE_RETRY_REASON_CODE,
        'policy_sha256': None, 'at': '2026-12-08T00:00:00Z',
        'assignment_id': assignment_id, 'source_sha': SOURCE,
        'contract_digest': 'c' * 64,
    }


class AgyQuotaRetryChecksTests(unittest.TestCase):
    def test_agy_quota_stop_is_a_retry_stop_only(self):
        record = _record(_quota_developer())
        self.assertEqual(start_failure.agy_record_checks(record),
                         start_failure.Verdict(False, 2))
        self.assertEqual(start_failure.agy_retry_checks(record),
                         start_failure.Verdict(True, None))
        self.assertEqual(start_failure.agy_retry_classify(
            record, lambda _sha, write_paths=None: True),
            start_failure.Verdict(True, None))

    def test_each_failed_evidence_check_keeps_the_retry_refused(self):
        cases = {
            'changed files present': (
                _record(_quota_developer(progress={
                    'state': 'QUOTA_EXHAUSTED', 'head_sha': SOURCE,
                    'changed_files': ['docs/note.md'],
                    'unfinished_checks': ['test_repair'], 'session_id': SESSION})), 2),
            'head is not the source': (
                _record(_quota_developer(source_sha='b' * 40)), 2),
            'no valid quota progress': (
                _record(_quota_developer(progress={'state': 'QUOTA_EXHAUSTED'})), 2),
            'cleanup not confirmed': (
                _record(_quota_developer(execution={
                    'status': 'BLOCKED', 'native_session_id': SESSION,
                    'cleanup_status': 'UNKNOWN'})), 4),
            'a committed result': (
                _record(_quota_developer(artifact='diff --git a/x b/x\n')), 3),
        }
        for name, (record, check) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(start_failure.agy_retry_checks(record),
                                 start_failure.Verdict(False, check))

    def test_derive_requires_the_complete_no_change_evidence(self):
        # #3887 F1: a record task retry-start refuses at check 3 (a non-null
        # usage or a non-empty top-level changed_files) must not become BLOCKED.
        cases = {
            'usage present': _quota_developer(usage={'input_tokens': 1}),
            'top-level changed files': _quota_developer(
                changed_files=['docs/note.md']),
        }
        for name, developer in cases.items():
            with self.subTest(case=name):
                record = _record(developer)
                self.assertEqual(start_failure.agy_retry_checks(record),
                                 start_failure.Verdict(False, 3))
                self.assertNotEqual(
                    task_advance.derive_repair_state(record, d6=_d6()), 'BLOCKED')
                self.assertNotEqual(
                    task_advance.derive_advance_repair_state(record, d6=_d6()),
                    'START_FAILED')

    def test_check_5_failure_keeps_both_readers_unknown(self):
        # #3887 F1: task retry-start check 5 (nothing later started) must hold
        # before an AGY quota stop derives BLOCKED/START_FAILED. A later
        # ordinary event or a tombstone keeps the former UNKNOWN reading.
        later = {
            'ordinary event': {'completion_events': [{'source': 'GITHUB'}]},
            'tombstone': {'completion_event_tombstones': [{'event_id': 'a' * 32}]},
        }
        for name, changes in later.items():
            with self.subTest(case=name):
                record = _record(_quota_developer(), **changes)
                self.assertEqual(start_failure.agy_retry_checks(record),
                                 start_failure.Verdict(False, 5))
                self.assertEqual(
                    task_advance.derive_repair_state(record, d6=_d6()),
                    'UNKNOWN')
                self.assertEqual(
                    task_advance.derive_advance_repair_state(record, d6=_d6()),
                    'UNKNOWN')

    def test_dirty_d6_refuses_check_6(self):
        record = _record(_quota_developer())
        self.assertEqual(
            start_failure.agy_retry_classify(
                record, lambda _sha, write_paths=None: False),
            start_failure.Verdict(False, 6))

    def test_derive_reads_the_stop_as_blocked_not_unknown(self):
        record = _record(_quota_developer())
        self.assertEqual(task_advance.derive_repair_state(record, d6=_d6()),
                         'BLOCKED')
        # Advance's reading is the #3258 retry-stop reading, but only when the
        # live D6 is clean at the claim head (retry-start check 6).
        self.assertEqual(
            task_advance.derive_advance_repair_state(record, d6=_d6()),
            'START_FAILED')
        # A dirty or moved D6 is not that stop, nor is an unconfirmed cleanup.
        self.assertNotEqual(
            task_advance.derive_repair_state(record, d6=_d6(dirty=True)),
            'BLOCKED')
        self.assertNotEqual(
            task_advance.derive_advance_repair_state(record, d6=_d6(dirty=True)),
            'START_FAILED')
        moved = _d6(result_head='b' * 40, recorded_result_head='b' * 40)
        self.assertNotEqual(
            task_advance.derive_advance_repair_state(record, d6=moved),
            'START_FAILED')
        uncleaned = _record(_quota_developer(execution={
            'status': 'BLOCKED', 'native_session_id': SESSION,
            'cleanup_status': 'UNKNOWN'}))
        self.assertNotEqual(
            task_advance.derive_repair_state(uncleaned, d6=_d6()), 'BLOCKED')

    def test_dirty_or_moved_d6_keeps_the_advance_reading_unknown(self):
        # #3887 F1: advance's wider retry-start reading needs the clean D6
        # check 6, so a dirty, moved or unreadable D6 keeps the former UNKNOWN.
        record = _record(_quota_developer())
        moved = dict(advance_fixture.d6(), result_head='b' * 40,
                     recorded_result_head='b' * 40)
        cases = {'dirty': advance_fixture.d6(clean=False), 'moved': moved}
        for name, d6 in cases.items():
            with self.subTest(case=name):
                self.assertEqual(
                    task_advance.derive_advance_repair_state(record, d6=d6),
                    'UNKNOWN')
        with patch.object(task_advance, '_d6_snapshot',
                          return_value={'state': 'D6_BINDING_UNAVAILABLE'}):
            self.assertEqual(
                task_advance.derive_advance_repair_state(record), 'UNKNOWN')

    def test_other_agy_stops_keep_their_former_reading(self):
        blocked = _record(_quota_developer(
            error_code='AGY_BLOCKED', progress=None,
            execution={'status': 'BLOCKED', 'native_session_id': None,
                       'cleanup_status': 'CONFIRMED'}))
        self.assertEqual(start_failure.agy_retry_checks(blocked),
                         start_failure.Verdict(False, 2))
        self.assertEqual(task_advance.derive_repair_state(blocked, d6=_d6()),
                         'BLOCKED')
        self.assertEqual(task_advance.derive_advance_repair_state(blocked),
                         'BLOCKED')


class AgyQuotaRetryStartCommandTests(unittest.TestCase):
    def _args(self, record):
        return Namespace(task_id=record['task_id'], executor_task='executor-1',
                         pm_session='pm-agy-quota-fixture')

    def _run(self, record, *, quota_code=None, delegate=None):
        delegate = delegate or Mock(return_value=0)

        class Store:
            def get(self, task_id):
                return record

        def evaluate(_worker, _owner_ref=None, _task_id=None):
            return SimpleNamespace(allowed=True, reason_code='OWNER_POLICY_ALLOWED')

        with ExitStack() as stack:
            stack.enter_context(patch('llmtool.pm_caller.check_caller',
                                      return_value=None))
            stack.enter_context(patch.object(cli.worker_dispatch, 'evaluate',
                                             side_effect=evaluate))
            stack.enter_context(patch.object(cli, '_quota_gate',
                                             return_value=(quota_code, None)))
            stack.enter_context(patch.object(cli, '_start_retry_count',
                                             return_value=0))
            stack.enter_context(patch.object(cli, '_start_retry_repair_packet',
                                             return_value=None))
            stack.enter_context(patch.object(cli, '_check_delegate_repair_cap',
                                             return_value=None))
            stack.enter_context(patch.object(cli, 'run_task_agy_delegate', delegate))
            status = cli.run_task_retry_start(
                self._args(record), store=Store(),
                d6_unchanged=lambda _sha, write_paths=None: True)
        return status, delegate

    def test_retry_start_admits_the_agy_quota_stop(self):
        record = _record(_quota_developer())
        status, delegate = self._run(record)
        self.assertEqual(status, 0)
        delegate.assert_called_once()
        kwargs = delegate.call_args.kwargs
        self.assertEqual(kwargs['expected_failed_developer'], record['developer'])

    def test_dispatch_gate_admits_the_real_agy_quota_stop(self):
        # #3887 F1: the TaskStore dispatch gate uses start_failure.agy_classify,
        # which must read the same no-change quota stop the command does.
        failed = _quota_developer(assignment_id='a' * 32, session_id='dev-quota-1')
        retry = {
            'state': 'DEVELOPER_PENDING', 'provider_profile': 'agy',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'source_sha': SOURCE, 'acceptance': ['The note exists.'],
            'assignment_id': 'd' * 32, 'session_id': 'dev-retry-1',
            'provider_type': None, 'model': None, 'artifact': None,
            'artifact_sha256': None, 'execution': None, 'usage': None,
            'error_code': None,
        }
        current = _record(failed)
        current['task_binding'] = {'contract_digest': 'c' * 64}
        current['record_sha256'] = 'e' * 64
        current['start_failures'] = []
        current['dispatch_audit'] = []
        entry = {
            'failed_developer': failed,
            'retry_assignment_id': retry['assignment_id'],
            'record_sha256': current['record_sha256'],
        }
        changes = {'developer': retry, 'start_failures': [entry]}
        expected = {
            'developer': copy.deepcopy(failed),
            'completion': copy.deepcopy(current['completion']),
            'd6_unchanged': lambda _sha, write_paths=None: True,
        }
        allowed = worker_dispatch.PolicyDecision(
            'agy', True, 'OWNER_POLICY_ALLOWED', 'b' * 64)
        with patch.object(worker_dispatch, 'evaluate', return_value=allowed):
            denial = worker_dispatch.authorize_task_store_change(
                current, changes, expected)
        self.assertIsNone(denial)
        started = [item for item in current['dispatch_audit']
                   if item.get('action') == 'START_RETRY']
        self.assertEqual(len(started), 1)
        self.assertEqual(started[0]['decision'], 'ALLOWED')
        self.assertEqual(started[0]['worker_key'], 'agy')
        self.assertEqual(started[0]['reason_code'],
                         start_failure.ACCOUNT_SIDE_RETRY_REASON_CODE)
        self.assertEqual(started[0]['assignment_id'], retry['assignment_id'])

    def test_retry_start_refuses_the_bad_evidence_as_on_main(self):
        cases = {
            'changed files present': _record(_quota_developer(progress={
                'state': 'QUOTA_EXHAUSTED', 'head_sha': SOURCE,
                'changed_files': ['docs/note.md'],
                'unfinished_checks': ['test_repair'], 'session_id': SESSION})),
            'cleanup not confirmed': _record(_quota_developer(execution={
                'status': 'BLOCKED', 'native_session_id': SESSION,
                'cleanup_status': 'UNKNOWN'})),
        }
        for name, record in cases.items():
            with self.subTest(case=name):
                delegate = Mock(return_value=0)
                with self.assertRaises(LLMToolError) as raised:
                    self._run(record, delegate=delegate)
                self.assertTrue(str(raised.exception).startswith(
                    'START_RETRY_NOT_START_FAILURE'), str(raised.exception))
                delegate.assert_not_called()

    def test_exhausted_quota_still_refuses_the_retry(self):
        record = _record(_quota_developer())
        delegate = Mock(return_value=0)
        with self.assertRaises(LLMToolError) as raised:
            self._run(record, quota_code='WORKER_QUOTA_FAIL', delegate=delegate)
        self.assertIn('WORKER_QUOTA_FAIL', str(raised.exception))
        delegate.assert_not_called()


class AgyQuotaAdvanceTests(unittest.TestCase):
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
        result = self._advance(_record(_quota_developer()))
        self.assertEqual(result['step'], 'DEVELOPER_START_FAILED')
        self.assertEqual(result['codes'], ['DEVELOPER_START_FAILED'])
        self.assertEqual(result['result'], {'repair_task_id': REPAIR_TASK})

    def test_check_5_failure_stops_at_repair_outcome_unknown(self):
        # #3887 F1: a later started run fails retry-start check 5, so advance
        # keeps the former UNKNOWN stop instead of offering REPAIR_RETRY.
        result = self._advance(_record(
            _quota_developer(), completion_events=[{'source': 'GITHUB'}]))
        self.assertEqual(result['step'], 'REPAIR_OUTCOME_UNKNOWN')
        self.assertIn('REPAIR_OUTCOME_UNKNOWN', result['codes'])

    def test_after_the_retry_a_later_advance_continues_the_repair(self):
        pending = copy.deepcopy(_record(_quota_developer()))
        pending['developer']['state'] = 'DEVELOPER_PENDING'
        result = self._advance(pending)
        self.assertEqual(result['step'], 'WAITING_REPAIR')

    def test_full_archive_retry_pending_is_recognized_from_the_audit(self):
        # #3887 F2: when start_failures is full the retry appends no entry, so
        # the rebuilt pending developer holds no quota evidence. The durable
        # account-side START_RETRY audit entry still proves it is that retry.
        pending = _record(_quota_developer())
        pending['developer'] = {
            'state': 'DEVELOPER_PENDING', 'provider_profile': 'agy',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'source_sha': SOURCE, 'acceptance': ['The note exists.'],
            'assignment_id': 'd' * 32, 'session_id': 'dev-retry-full',
            'provider_type': None, 'model': None, 'artifact': None,
            'artifact_sha256': None, 'execution': None, 'usage': None,
            'error_code': None,
        }
        pending['start_failures'] = [
            _archive_entry(_quota_developer(
                assignment_id='a' * 32, session_id='dev-quota-1'), 'b' * 32),
            _archive_entry(_quota_developer(
                assignment_id='c' * 32, session_id='dev-quota-2'), 'e' * 32),
        ]
        pending['dispatch_audit'] = [_audit_entry('d' * 32)]
        self.assertEqual(task_advance.derive_repair_state(pending, d6=_d6()),
                         'PENDING')
        self.assertEqual(
            task_advance.derive_advance_repair_state(pending, d6=_d6()), 'PENDING')
        result = self._advance(pending)
        self.assertEqual(result['step'], 'WAITING_REPAIR')


if __name__ == '__main__':
    unittest.main()
