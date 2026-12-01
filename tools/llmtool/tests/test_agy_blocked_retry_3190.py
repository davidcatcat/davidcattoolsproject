"""#3190: an AGY repair that answered BLOCKED can be retried.

An AGY repair whose Developer record is state BLOCKED with error code
AGY_BLOCKED (the run ended with no change and a final reply that starts with
BLOCKED) used to derive UNKNOWN, so task advance stopped REPAIR_OUTCOME_UNKNOWN
and a manual task repair only replayed the dispatched claim. With the run ended
and its cleanup CONFIRMED it now counts as a no-change result like Claude's
CLAUDE_NO_CHANGES: advance offers REPAIR_RETRY and the manual retry (#2974)
admits it and starts a new run. A run whose cleanup is not confirmed stays an
unknown outcome. Claude no-changes and start-failure behaviour is unchanged.

The records hold no credential-shaped text.
"""
import unittest

from llmtool import review_repair, task_advance

import test_review_repair as base
import test_task_advance as advance_fixture


def setUpModule():
    base.setUpModule()
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()
    base.tearDownModule()


def _agy_blocked(task_id, *, execution='CONFIRMED', error_code='AGY_BLOCKED',
                 state='BLOCKED'):
    """A repair Task whose AGY run ended BLOCKED, as the AGY route records it."""
    if execution is None or type(execution) is dict:
        recorded = execution
    else:
        recorded = {'status': 'DONE', 'cleanup_status': execution}
    return {'task_id': task_id, 'developer': {
        'provider_profile': 'agy', 'state': state, 'error_code': error_code,
        'artifact': None, 'artifact_sha256': None, 'execution': recorded}}


def _claude_no_changes(task_id):
    return {'task_id': task_id, 'developer': {
        'provider_profile': 'claude', 'state': 'BLOCKED',
        'error_code': 'CLAUDE_NO_CHANGES', 'artifact': None,
        'artifact_sha256': None, 'execution': None}}


def _advance_step(repair_state, **claim_fields):
    head = advance_fixture.HEAD
    claim = {'pr': 17, 'head_sha': head, 'version': 1, 'state': 'DISPATCHED'}
    related = {'events': [{'source': 'REVIEWER', 'source_sha': head, 'version': 1,
                           'outcome': 'REVIEW_FAIL'}],
               'repair_claims': [dict({'head_sha': head, 'state': 'DISPATCHED',
                                       'repair_state': repair_state}, **claim_fields)]}
    return task_advance.decide(
        advance_fixture.base_record(review_dispatch_claim=[claim]), advance_fixture.d6(),
        advance_fixture.PR, related)


class DeriveAgyBlockedTests(unittest.TestCase):
    def test_ended_and_cleaned_up_is_blocked_and_retried(self):
        record = _agy_blocked('1' * 32)
        state = task_advance.derive_repair_state(record)
        self.assertEqual(state, 'BLOCKED')
        self.assertEqual(_advance_step(state), 'REPAIR_RETRY')

    def test_cleanup_not_confirmed_stays_unknown(self):
        for execution in (None, {}, {'status': 'DONE'},
                          'PENDING', 'FAILED', 'UNKNOWN', 'NOT_STARTED', ''):
            with self.subTest(execution=execution):
                record = _agy_blocked('1' * 32, execution=execution)
                state = task_advance.derive_repair_state(record)
                self.assertEqual(state, 'UNKNOWN')
                self.assertEqual(
                    _advance_step(state, unknown_reason='REPAIR_CLEANUP_NOT_CONFIRMED'),
                    'REPAIR_OUTCOME_UNKNOWN')

    def test_malformed_execution_stays_unknown(self):
        for execution in ('CONFIRMED-ish', ['CONFIRMED']):
            with self.subTest(execution=execution):
                record = _agy_blocked('1' * 32)
                record['developer']['execution'] = execution
                self.assertEqual(task_advance.derive_repair_state(record), 'UNKNOWN')

    def test_other_agy_blocked_codes_stay_unknown(self):
        for error_code in ('AGY_EMPTY_RESULT', 'AGY_DISPATCH_DENIED', 'AGY_RESULT_UNKNOWN',
                           'AGY_BLOCKED_OTHER', None):
            with self.subTest(error_code=error_code):
                record = _agy_blocked('1' * 32, error_code=error_code)
                self.assertEqual(task_advance.derive_repair_state(record), 'UNKNOWN')

    def test_agy_blocked_code_outside_the_blocked_state_is_not_a_no_change(self):
        for state in ('DEVELOPER_RESPONDED', 'DEVELOPER_DISPATCHING', 'DEVELOPER_PENDING'):
            with self.subTest(state=state):
                record = _agy_blocked('1' * 32, state=state)
                self.assertNotEqual(task_advance.derive_repair_state(record), 'BLOCKED')

    def test_non_dict_developer_is_unknown(self):
        self.assertEqual(task_advance.derive_repair_state({'task_id': '1' * 32}), 'UNKNOWN')
        self.assertEqual(task_advance.derive_repair_state(
            {'task_id': '1' * 32, 'developer': 'BLOCKED'}), 'UNKNOWN')


class ExistingBehaviourTests(unittest.TestCase):
    def test_claude_no_changes_is_still_blocked_and_retried(self):
        state = task_advance.derive_repair_state(_claude_no_changes('1' * 32))
        self.assertEqual(state, 'BLOCKED')
        self.assertEqual(_advance_step(state), 'REPAIR_RETRY')

    def test_start_failure_is_still_start_failed(self):
        record = advance_fixture.start_failed_repair_record()
        state = task_advance.derive_repair_state(record)
        self.assertEqual(state, 'START_FAILED')
        self.assertEqual(_advance_step(state), 'DEVELOPER_START_FAILED')

    def test_unknown_outcome_with_checked_reason_is_still_retried(self):
        self.assertEqual(_advance_step('UNKNOWN', unknown_reason=None), 'REPAIR_RETRY')
        self.assertEqual(_advance_step('UNKNOWN', unknown_reason='REPAIR_D6_DIRTY_OR_MOVED'),
                         'REPAIR_OUTCOME_UNKNOWN')


class ManualAdmissionTests(unittest.TestCase):
    @staticmethod
    def _store(get):
        return type('Store', (), {'get': staticmethod(get)})

    def test_ended_and_cleaned_up_is_admitted(self):
        store = self._store(lambda task_id: _agy_blocked(task_id))
        self.assertTrue(review_repair._repair_retry_admitted(
            store, {'repair_task_id': '2' * 32}))

    def test_cleanup_not_confirmed_keeps_the_replay(self):
        for execution in (None, {}, 'PENDING', 'FAILED', 'UNKNOWN'):
            with self.subTest(execution=execution):
                store = self._store(
                    lambda task_id, execution=execution: _agy_blocked(
                        task_id, execution=execution))
                self.assertFalse(review_repair._repair_retry_admitted(
                    store, {'repair_task_id': '2' * 32}))

    def test_claude_no_changes_is_still_admitted(self):
        store = self._store(lambda task_id: _claude_no_changes(task_id))
        self.assertTrue(review_repair._repair_retry_admitted(
            store, {'repair_task_id': '2' * 32}))

    def test_start_failure_is_still_not_admitted(self):
        store = self._store(lambda task_id: advance_fixture.start_failed_repair_record(
            task_id=task_id))
        self.assertFalse(review_repair._repair_retry_admitted(
            store, {'repair_task_id': '3' * 32}))


class ManualRetryTests(unittest.TestCase):
    setUp = base.ReviewRepairTests.setUp
    tearDown = base.ReviewRepairTests.tearDown
    dispatch = base.ReviewRepairTests.dispatch
    _confirm_rca = base.ReviewRepairTests._confirm_rca

    def _answered(self, build):
        self.dispatch()
        record = self.store.get(base.TASK)
        first = record['review_repair_claims'][0]
        self.assertEqual(first['state'], 'DISPATCHED')
        repair = build(first['repair_task_id'])
        self.store = base.TempTaskStore(self.temp.name, [record, repair])
        self._confirm_rca()
        record = self.store.get(base.TASK)
        self.store = base.TempTaskStore(self.temp.name, [record, repair])
        return first

    def test_same_verdict_retries_an_ended_agy_blocked_repair(self):
        first = self._answered(_agy_blocked)
        calls = len(self.calls)
        result = self.dispatch()
        claims = self.store.get(base.TASK)['review_repair_claims']
        self.assertEqual([claim['state'] for claim in claims], ['FAILED', 'DISPATCHED'])
        self.assertEqual(result['claim']['attempt'], 2)
        self.assertEqual(claims[0]['repair_task_id'], first['repair_task_id'])
        self.assertNotEqual(claims[1]['repair_task_id'], first['repair_task_id'])
        self.assertEqual(len(self.calls), calls + 1)

    def test_same_verdict_still_replays_when_cleanup_is_not_confirmed(self):
        first = self._answered(lambda task_id: _agy_blocked(task_id, execution='PENDING'))
        calls = len(self.calls)
        result = self.dispatch()
        claims = self.store.get(base.TASK)['review_repair_claims']
        self.assertTrue(result['replayed'])
        self.assertEqual(result['repair_task_id'], first['repair_task_id'])
        self.assertEqual([claim['state'] for claim in claims], ['DISPATCHED'])
        self.assertEqual(len(self.calls), calls)

    def test_same_verdict_still_retries_a_claude_no_changes_repair(self):
        first = self._answered(_claude_no_changes)
        calls = len(self.calls)
        self.dispatch()
        claims = self.store.get(base.TASK)['review_repair_claims']
        self.assertEqual([claim['state'] for claim in claims], ['FAILED', 'DISPATCHED'])
        self.assertNotEqual(claims[1]['repair_task_id'], first['repair_task_id'])
        self.assertEqual(len(self.calls), calls + 1)


if __name__ == '__main__':
    unittest.main()
