"""#3828: a Claude repair stopped by quota after partial work can be retried once clean.

A Claude Developer review repair that stopped BLOCKED with
CLAUDE_QUOTA_EXHAUSTED after changing files (non-empty progress.changed_files),
with no committed result, used to derive UNKNOWN, so task advance stopped at
REPAIR_OUTCOME_UNKNOWN and manual task repair only replayed the claim. Once the
live D6 is clean at the claim head (source_sha), derive_repair_state now returns
BLOCKED so task advance offers REPAIR_RETRY and manual review repair admits it.
A dirty or moved D6 keeps UNKNOWN and is never retried over. No-change Claude
quota stops, other Claude BLOCKED codes, AGY quota stops, AGY non-zero exits
and the worker quota gate behave as before.

The records are synthetic and hold no credential-shaped text.
"""
import unittest
from unittest.mock import patch

from llmtool import review_repair, start_failure, task_advance
from llmtool.errors import LLMToolError

import test_review_repair as base
import test_task_advance as advance_fixture


HEAD = advance_fixture.HEAD
REPAIR_TASK = '3' * 32
SESSION = 'synthetic-session-3828'


def setUpModule():
    base.setUpModule()
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()
    base.tearDownModule()


def _claude_quota_partial(task_id, *, changed_files=('src/module.py',),
                          cleanup='CONFIRMED', exec_status='BLOCKED',
                          state='BLOCKED', error_code='CLAUDE_QUOTA_EXHAUSTED',
                          artifact=None, source_sha=HEAD, progress_head=HEAD,
                          progress_state='QUOTA_EXHAUSTED',
                          provider_profile='claude'):
    """A repair Task whose Claude run stopped on quota after changing files."""
    progress = {
        'state': progress_state,
        'head_sha': progress_head,
        'changed_files': list(changed_files),
        'unfinished_checks': ['UNKNOWN'],
        'session_id': SESSION,
    }
    developer = {
        'provider_profile': provider_profile,
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'state': state,
        'error_code': error_code,
        'artifact': artifact,
        'artifact_sha256': None if artifact is None else 'f' * 64,
        'usage': None,
        'source_sha': source_sha,
        'progress': progress,
        'execution': {
            'status': exec_status,
            'cleanup_status': cleanup,
            'native_session_id': SESSION,
            'process_exit_code': 1,
        },
    }
    return {
        'task_id': task_id,
        'developer': developer,
        'completion': {
            'executor_task_id': 'executor-1',
            'state': 'WAITING_EXECUTOR',
            'evidence': {'result_head': None},
        },
        'completion_events': [],
        'review_repair_claims': [],
    }


def _parent():
    return advance_fixture.base_record(
        review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                'state': 'DISPATCHED'}],
        review_repair_claims=[{'head_sha': HEAD, 'state': 'DISPATCHED',
                               'repair_task_id': REPAIR_TASK}])


class _Store:
    def __init__(self, parent, repair):
        self.parent = parent
        self.repair = repair
        self.writes = []

    def get(self, task_id):
        return self.repair if task_id == REPAIR_TASK else self.parent

    def compare_and_update(self, *args, **kwargs):
        self.writes.append((args, kwargs))


def _retry_store(record):
    return type('Store', (), {'get': staticmethod(lambda task_id: record)})()


class DeriveTests(unittest.TestCase):
    def test_clean_d6_is_blocked_and_admitted(self):
        record = _claude_quota_partial('2' * 32)
        clean = advance_fixture.d6()
        self.assertEqual(task_advance.derive_repair_state(record, d6=clean), 'BLOCKED')
        self.assertEqual(task_advance.derive_advance_repair_state(record, d6=clean), 'BLOCKED')
        store = _retry_store(record)
        with patch.object(task_advance, '_d6_snapshot', return_value=clean):
            self.assertEqual(task_advance.derive_repair_state(record), 'BLOCKED')
            self.assertTrue(review_repair._repair_retry_admitted(
                store, {'repair_task_id': '2' * 32}))

    def test_dirty_moved_or_unreadable_d6_stays_unknown_and_not_admitted(self):
        record = _claude_quota_partial('2' * 32)
        dirty = advance_fixture.d6(clean=False)
        self.assertEqual(task_advance.derive_repair_state(record, d6=dirty), 'UNKNOWN')
        self.assertEqual(task_advance.derive_advance_repair_state(record, d6=dirty), 'UNKNOWN')
        with patch.object(task_advance, '_d6_snapshot', return_value=dirty):
            self.assertEqual(task_advance.derive_repair_state(record), 'UNKNOWN')
            self.assertFalse(review_repair._repair_retry_admitted(
                _retry_store(record), {'repair_task_id': '2' * 32}))

        moved = dict(advance_fixture.d6(), result_head='b' * 40,
                     recorded_result_head='b' * 40)
        self.assertEqual(task_advance.derive_repair_state(record, d6=moved), 'UNKNOWN')

        with patch.object(task_advance, '_d6_snapshot',
                          return_value={'state': 'D6_BINDING_UNAVAILABLE'}):
            self.assertEqual(task_advance.derive_repair_state(record), 'UNKNOWN')
            self.assertFalse(review_repair._repair_retry_admitted(
                _retry_store(record), {'repair_task_id': '2' * 32}))

    def test_committed_result_and_unconfirmed_cleanup_stay_unknown(self):
        clean = advance_fixture.d6()
        committed = _claude_quota_partial(
            '2' * 32, artifact='diff --git a/src/module.py b/src/module.py\n')
        self.assertEqual(task_advance.derive_repair_state(committed, d6=clean), 'UNKNOWN')
        for cleanup in (None, 'UNKNOWN', 'PENDING', 'FAILED'):
            with self.subTest(cleanup=cleanup):
                rec = _claude_quota_partial('2' * 32, cleanup=cleanup)
                self.assertEqual(task_advance.derive_repair_state(rec, d6=clean), 'UNKNOWN')
        for exec_status in (None, 'DONE', 'RUNNING'):
            with self.subTest(exec_status=exec_status):
                rec = _claude_quota_partial('2' * 32, exec_status=exec_status)
                self.assertEqual(task_advance.derive_repair_state(rec, d6=clean), 'UNKNOWN')

    def test_no_change_claude_quota_stop_behaves_as_before(self):
        record = _claude_quota_partial('2' * 32, changed_files=())
        clean = advance_fixture.d6()
        self.assertTrue(start_failure.retry_checks(record).start_failure)
        self.assertEqual(task_advance.derive_repair_state(record, d6=clean), 'UNKNOWN')
        self.assertEqual(task_advance.derive_advance_repair_state(record, d6=clean),
                         'START_FAILED')

    def test_other_claude_blocked_codes_behave_as_before(self):
        clean = advance_fixture.d6()
        no_changes = _claude_quota_partial('2' * 32, changed_files=(),
                                           error_code='CLAUDE_NO_CHANGES')
        self.assertEqual(task_advance.derive_repair_state(no_changes, d6=clean), 'BLOCKED')
        for code in ('CLAUDE_OUTPUT_TOO_LARGE', 'CLAUDE_WRITE_SCOPE_VIOLATION',
                     'CLAUDE_RESULT_UNKNOWN'):
            with self.subTest(error_code=code):
                rec = _claude_quota_partial('2' * 32, error_code=code)
                self.assertEqual(task_advance.derive_repair_state(rec, d6=clean), 'UNKNOWN')

    def test_agy_quota_stop_and_nonzero_exit_behave_as_before(self):
        clean = advance_fixture.d6()
        for changed in ((), ('src/module.py',)):
            with self.subTest(changed_files=changed):
                agy_quota = _claude_quota_partial(
                    '2' * 32, changed_files=changed, provider_profile='agy',
                    error_code='AGY_QUOTA_EXHAUSTED')
                self.assertEqual(task_advance.derive_repair_state(agy_quota, d6=clean),
                                 'UNKNOWN')
        agy_nonzero = {
            'task_id': '2' * 32,
            'developer': {
                'provider_profile': 'agy',
                'state': 'BLOCKED',
                'error_code': 'AGY_EXIT_NONZERO',
                'artifact': None,
                'artifact_sha256': None,
                'source_sha': HEAD,
                'execution': {'status': 'BLOCKED', 'cleanup_status': 'CONFIRMED',
                              'process_exit_code': 1},
            },
            'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_EXECUTOR',
                           'evidence': {'result_head': None}},
        }
        self.assertEqual(task_advance.derive_repair_state(agy_nonzero, d6=clean), 'BLOCKED')


class AdvanceTests(unittest.TestCase):
    def _advance(self, repair, d6):
        parent = _parent()
        store = _Store(parent, repair)
        calls = []

        def repair_review(**kwargs):
            calls.append(kwargs)
            return {'state': 'DISPATCHED'}

        with patch.object(task_advance, '_d6_snapshot', return_value=d6), \
             patch.object(task_advance, '_pr_snapshot', return_value=advance_fixture.PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_FAIL', 'findings_count': 1}]):
            result = task_advance.advance(
                task_id=parent['task_id'], store=store, pr_number=17,
                github_get=lambda _path: [],
                repair_review_call=repair_review)
        return result, calls, store

    def test_clean_d6_retries_instead_of_stopping_unknown(self):
        result, calls, store = self._advance(
            _claude_quota_partial(REPAIR_TASK), advance_fixture.d6())
        self.assertEqual(result['step'], 'REPAIR_RETRY')
        self.assertNotIn('REPAIR_OUTCOME_UNKNOWN', result.get('codes', []))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['retry_claim_id'], REPAIR_TASK)
        self.assertEqual(store.writes, [])

    def test_dirty_d6_is_not_retried(self):
        result, calls, _store = self._advance(
            _claude_quota_partial(REPAIR_TASK), advance_fixture.d6(clean=False))
        self.assertNotEqual(result['step'], 'REPAIR_RETRY')
        self.assertEqual(calls, [])


class ManualRetryTests(unittest.TestCase):
    setUp = base.ReviewRepairTests.setUp
    tearDown = base.ReviewRepairTests.tearDown
    dispatch = base.ReviewRepairTests.dispatch
    _confirm_rca = base.ReviewRepairTests._confirm_rca

    def _answered(self):
        record = self.store.get(base.TASK)
        record['developer']['provider_profile'] = 'claude'
        record['developer']['backend_session_semantics'] = 'CLI_REPORTED_SESSION_ID'
        self.store = base.TempTaskStore(self.temp.name, [record])
        self.dispatch()
        record = self.store.get(base.TASK)
        first = record['review_repair_claims'][0]
        self.assertEqual(first['state'], 'DISPATCHED')
        repair = _claude_quota_partial(
            first['repair_task_id'],
            source_sha=first['head_sha'],
            progress_head=first['head_sha'],
        )
        self.store = base.TempTaskStore(self.temp.name, [record, repair])
        self._confirm_rca()
        record = self.store.get(base.TASK)
        self.store = base.TempTaskStore(self.temp.name, [record, repair])
        return first

    @staticmethod
    def _snapshot(first, *, clean):
        return dict(advance_fixture.d6(clean=clean),
                    result_head=first['head_sha'],
                    recorded_result_head=first['head_sha'])

    def test_same_verdict_retries_partial_claude_quota_stop_when_d6_clean(self):
        first = self._answered()
        calls = len(self.calls)
        with patch.object(task_advance, '_d6_snapshot',
                          return_value=self._snapshot(first, clean=True)):
            result = self.dispatch()
        claims = self.store.get(base.TASK)['review_repair_claims']
        self.assertEqual([claim['state'] for claim in claims], ['FAILED', 'DISPATCHED'])
        self.assertEqual(result['claim']['attempt'], 2)
        self.assertEqual(claims[0]['repair_task_id'], first['repair_task_id'])
        self.assertNotEqual(claims[1]['repair_task_id'], first['repair_task_id'])
        self.assertEqual(len(self.calls), calls + 1)

    def test_same_verdict_still_replays_when_d6_is_dirty(self):
        first = self._answered()
        calls = len(self.calls)
        with patch.object(task_advance, '_d6_snapshot',
                          return_value=self._snapshot(first, clean=False)):
            result = self.dispatch()
        claims = self.store.get(base.TASK)['review_repair_claims']
        self.assertTrue(result['replayed'])
        self.assertEqual(result['repair_task_id'], first['repair_task_id'])
        self.assertEqual([claim['state'] for claim in claims], ['DISPATCHED'])
        self.assertEqual(len(self.calls), calls)

    def test_fresh_worker_quota_fail_blocks_admitted_retry(self):
        first = self._answered()
        calls = len(self.calls)
        with patch.object(task_advance, '_d6_snapshot',
                          return_value=self._snapshot(first, clean=True)), \
             patch.object(review_repair.worker_availability, 'fresh_quota_fail',
                          return_value=True) as quota_gate:
            with self.assertRaises(LLMToolError) as raised:
                self.dispatch()
        self.assertEqual(getattr(raised.exception, 'review_repair_code', None),
                         review_repair.worker_availability.REFUSAL_CODE)
        quota_gate.assert_called_once_with(self.store, 'claude-developer')
        self.assertEqual(len(self.calls), calls)


if __name__ == '__main__':
    unittest.main()
