"""#3794: an AGY repair that exited non-zero and cleaned up can be retried.

An AGY repair whose Developer record is state BLOCKED with error code
AGY_EXIT_NONZERO used to derive UNKNOWN, so task advance stopped
REPAIR_OUTCOME_UNKNOWN and a manual task repair only replayed the claim. When
the run ended with a recorded non-zero process exit, cleanup CONFIRMED, no
committed result and a clean D6 at the claim head, it now counts as a no-change
result like AGY_BLOCKED (#3190): advance offers REPAIR_RETRY and the manual
retry admits it. The record-only manual retry admission reads the live D6 too,
so a D6 with leftover edits is never retried. A missing or zero exit code, an
unconfirmed cleanup, another route with the same code and an AGY_BLOCKED answer
keep their previous outcomes.

The records are synthetic and hold no credential-shaped text.
"""
import unittest
from unittest.mock import patch

from llmtool import review_repair, task_advance

import test_review_repair as base
import test_task_advance as advance_fixture


HEAD = advance_fixture.HEAD
REPAIR_TASK = '3' * 32


def setUpModule():
    base.setUpModule()
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()
    base.tearDownModule()


def _agy_exit_nonzero(task_id, *, cleanup='CONFIRMED', state='BLOCKED',
                      error_code='AGY_EXIT_NONZERO', artifact=None,
                      changed_files=None, progress=None, source_sha=HEAD,
                      process_exit_code=1):
    """A repair Task whose AGY run exited non-zero, as the AGY route records it."""
    developer = {
        'provider_profile': 'agy', 'state': state, 'error_code': error_code,
        'artifact': artifact,
        'artifact_sha256': None if artifact is None else 'f' * 64,
        'source_sha': source_sha,
        'execution': {'status': 'BLOCKED', 'cleanup_status': cleanup,
                      'process_exit_code': process_exit_code},
    }
    if changed_files is not None:
        developer['changed_files'] = changed_files
    if progress is not None:
        developer['progress'] = progress
    return {'task_id': task_id, 'developer': developer,
            'completion': {'executor_task_id': 'executor-1',
                           'state': 'WAITING_EXECUTOR',
                           'evidence': {'result_head': None}},
            'completion_events': [], 'review_repair_claims': []}


def _claude_exit_nonzero(task_id):
    record = _agy_exit_nonzero(task_id)
    record['developer']['provider_profile'] = 'claude'
    return record


def _agy_blocked(task_id):
    return {'task_id': task_id, 'developer': {
        'provider_profile': 'agy', 'state': 'BLOCKED',
        'error_code': 'AGY_BLOCKED', 'artifact': None,
        'artifact_sha256': None,
        'execution': {'status': 'DONE', 'cleanup_status': 'CONFIRMED'}}}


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
    def test_clean_d6_is_blocked_and_retried(self):
        record = _agy_exit_nonzero('2' * 32)
        clean = advance_fixture.d6()
        self.assertEqual(task_advance.derive_repair_state(record, d6=clean), 'BLOCKED')
        store = _retry_store(record)
        # The manual retry admission passes no snapshot; its record-only read
        # must still check the live D6 before admitting the retry.
        with patch.object(task_advance, '_d6_snapshot', return_value=clean):
            self.assertEqual(task_advance.derive_repair_state(record), 'BLOCKED')
            self.assertTrue(review_repair._repair_retry_admitted(
                store, {'repair_task_id': '2' * 32}))

    def test_dirty_d6_is_unknown_and_not_admitted(self):
        record = _agy_exit_nonzero('2' * 32)
        dirty = advance_fixture.d6(clean=False)
        self.assertEqual(task_advance.derive_repair_state(record, d6=dirty), 'UNKNOWN')
        store = _retry_store(record)
        with patch.object(task_advance, '_d6_snapshot', return_value=dirty):
            self.assertEqual(task_advance.derive_repair_state(record), 'UNKNOWN')
            self.assertFalse(review_repair._repair_retry_admitted(
                store, {'repair_task_id': '2' * 32}))

    def test_unreadable_live_d6_stays_unknown(self):
        record = _agy_exit_nonzero('2' * 32)
        with patch.object(task_advance, '_d6_snapshot',
                          return_value={'state': 'D6_BINDING_UNAVAILABLE'}):
            self.assertEqual(task_advance.derive_repair_state(record), 'UNKNOWN')
            self.assertFalse(review_repair._repair_retry_admitted(
                _retry_store(record), {'repair_task_id': '2' * 32}))

    def test_leftover_edits_keep_the_current_outcome(self):
        record = _agy_exit_nonzero('1' * 32, changed_files=['src/module.py'])
        self.assertEqual(task_advance.derive_repair_state(record), 'UNKNOWN')
        store = _retry_store(record)
        self.assertFalse(review_repair._repair_retry_admitted(
            store, {'repair_task_id': '2' * 32}))

        clean_record = _agy_exit_nonzero('1' * 32)
        self.assertEqual(task_advance.derive_repair_state(
            clean_record, d6=advance_fixture.d6(clean=False)), 'UNKNOWN')
        self.assertEqual(task_advance.derive_advance_repair_state(
            clean_record, d6=advance_fixture.d6(clean=False)), 'UNKNOWN')

        moved = dict(advance_fixture.d6(), result_head='b' * 40,
                     recorded_result_head='b' * 40)
        self.assertEqual(task_advance.derive_repair_state(
            clean_record, d6=moved), 'UNKNOWN')

    def test_missing_or_zero_exit_code_is_not_this_outcome(self):
        for exit_code in (None, 0):
            with self.subTest(process_exit_code=exit_code):
                record = _agy_exit_nonzero('1' * 32, process_exit_code=exit_code)
                self.assertEqual(task_advance.derive_repair_state(
                    record, d6=advance_fixture.d6()), 'UNKNOWN')
                self.assertFalse(review_repair._repair_retry_admitted(
                    _retry_store(record), {'repair_task_id': '2' * 32}))

        missing = _agy_exit_nonzero('1' * 32)
        del missing['developer']['execution']['process_exit_code']
        self.assertEqual(task_advance.derive_repair_state(
            missing, d6=advance_fixture.d6()), 'UNKNOWN')
        with patch.object(task_advance, '_d6_snapshot', return_value=advance_fixture.d6()):
            self.assertFalse(review_repair._repair_retry_admitted(
                _retry_store(missing), {'repair_task_id': '2' * 32}))

    def test_cleanup_not_confirmed_stays_unknown(self):
        for cleanup in (None, 'UNKNOWN', 'PENDING', 'FAILED'):
            with self.subTest(cleanup=cleanup):
                record = _agy_exit_nonzero('1' * 32, cleanup=cleanup)
                self.assertEqual(task_advance.derive_repair_state(
                    record, d6=advance_fixture.d6()), 'UNKNOWN')
                self.assertEqual(task_advance.derive_repair_state(record), 'UNKNOWN')

    def test_other_route_with_the_same_code_stays_unknown(self):
        self.assertEqual(task_advance.derive_repair_state(
            _claude_exit_nonzero('1' * 32), d6=advance_fixture.d6()), 'UNKNOWN')

    def test_agy_blocked_keeps_its_state(self):
        self.assertEqual(task_advance.derive_repair_state(_agy_blocked('1' * 32)),
                         'BLOCKED')

    def test_committed_result_is_not_this_outcome(self):
        record = _agy_exit_nonzero(
            '1' * 32, artifact='diff --git a/src/module.py b/src/module.py\n')
        self.assertEqual(task_advance.derive_repair_state(
            record, d6=advance_fixture.d6()), 'UNKNOWN')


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
            _agy_exit_nonzero(REPAIR_TASK), advance_fixture.d6())
        self.assertEqual(result['step'], 'REPAIR_RETRY')
        self.assertNotIn('REPAIR_OUTCOME_UNKNOWN', result.get('codes', []))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['retry_claim_id'], REPAIR_TASK)
        self.assertEqual(store.writes, [])


class ManualRetryTests(unittest.TestCase):
    setUp = base.ReviewRepairTests.setUp
    tearDown = base.ReviewRepairTests.tearDown
    dispatch = base.ReviewRepairTests.dispatch
    _confirm_rca = base.ReviewRepairTests._confirm_rca

    def _answered(self):
        self.dispatch()
        record = self.store.get(base.TASK)
        first = record['review_repair_claims'][0]
        self.assertEqual(first['state'], 'DISPATCHED')
        repair = _agy_exit_nonzero(first['repair_task_id'],
                                   source_sha=first['head_sha'])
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

    def test_same_verdict_retries_an_ended_nonzero_exit(self):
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


if __name__ == '__main__':
    unittest.main()
