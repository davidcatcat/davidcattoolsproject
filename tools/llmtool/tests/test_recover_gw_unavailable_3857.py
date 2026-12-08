"""#3857: a gw-agent DEVELOPER_UNAVAILABLE record with no process is no D6 process.

gw-agent runs through the API gateway and never owns a local process. When such
a repair Task ended DEVELOPER_UNAVAILABLE after a budget overrun, its execution
record names no process, but the D6 process reader used to answer UNKNOWN and
refuse #2492 recovery. Shaped like the real gw repair Tasks bound to one D6.
"""
import contextlib
import unittest
from unittest import mock

import test_recover_review_no_launch_2492 as base
from test_recover_ec2_claim_2475 import EXECUTOR
from llmtool import review_repair_recovery as rec
from llmtool.errors import LLMToolError
from llmtool.task_store import new_id


@contextlib.contextmanager
def _neighbour_on_d6(store, record):
    """One more Task record bound to the same D6, visible to every reader."""
    neighbour_id = new_id()
    real_ids, real_get = store.task_ids, store.get

    def get(task_id, *args, **kwargs):
        if task_id == neighbour_id:
            return dict(record)
        return real_get(task_id, *args, **kwargs)

    with mock.patch.object(store, 'task_ids', lambda: [*real_ids(), neighbour_id]), \
            mock.patch.object(store, 'get', get):
        yield


@contextlib.contextmanager
def _unreadable_neighbour_on_d6(store):
    """One more Task record that cannot be read, visible to every reader."""
    neighbour_id = new_id()
    real_ids, real_get = store.task_ids, store.get

    def get(task_id, *args, **kwargs):
        if task_id == neighbour_id:
            raise RuntimeError('unreadable record')
        return real_get(task_id, *args, **kwargs)

    with mock.patch.object(store, 'task_ids', lambda: [*real_ids(), neighbour_id]), \
            mock.patch.object(store, 'get', get):
        yield


def _neighbour(state, execution, profile='gw-agent'):
    developer = {'state': state, 'executor_task_id': EXECUTOR, 'execution': execution}
    if profile is not None:
        developer['provider_profile'] = profile
    return {'task_id': 'x', 'developer': developer}


class RecoverGwUnavailableTests(unittest.TestCase):
    # The #2492 fixture (setUp and helpers) without re-running its tests.
    setUp = base.RecoverReviewNoLaunchTests.setUp
    _cas = base.RecoverReviewNoLaunchTests._cas
    _claim = base.RecoverReviewNoLaunchTests._claim

    def _recover(self, **kwargs):
        # The real D6 process reader, not the injected one of the #2492 fixture.
        return base.RecoverReviewNoLaunchTests._recover(
            self, process_status=None, **kwargs)

    def _refused(self):
        with self.assertRaises(LLMToolError) as caught:
            self._recover()
        self.assertEqual(caught.exception.review_repair_code,
                         'REPAIR_RECOVERY_EVIDENCE_INVALID')

    def test_gw_agent_unavailable_without_a_process_is_no_process(self):
        # gw-agent Tasks bind their D6 through completion, so both shapes are real.
        records = (_neighbour('DEVELOPER_UNAVAILABLE', {'status': 'FAILED'}),
                   {'task_id': 'x', 'completion': {'executor_task_id': EXECUTOR},
                    'developer': {'state': 'DEVELOPER_UNAVAILABLE',
                                  'provider_profile': 'gw-agent',
                                  'execution': {'status': 'FAILED'}}})
        for record in records:
            with self.subTest(record=record):
                self.setUp()
                with _neighbour_on_d6(self.store, record):
                    self.assertEqual(rec._d6_process_status(self.store, EXECUTOR), 'NONE')
                    result = self._recover()
                self.assertTrue(result['recovered'])
                self.assertEqual(self._claim()['state'], 'CLAIMED')

    def test_the_same_record_on_another_route_stays_unknown(self):
        for profile in ('opencode', 'claude', 'agy', 'codex'):
            with self.subTest(profile=profile):
                self.setUp()
                with _neighbour_on_d6(
                        self.store,
                        _neighbour('DEVELOPER_UNAVAILABLE', {'status': 'FAILED'}, profile)):
                    self.assertEqual(rec._d6_process_status(self.store, EXECUTOR), 'UNKNOWN')
                    self._refused()
                self.assertEqual(self._claim()['state'], 'UNKNOWN')

    def test_a_gw_agent_record_that_names_a_process_keeps_liveness(self):
        for keys in (('pid', 'start_time', 'pgid'),
                     ('child_pid', 'child_start_time', 'child_pgid')):
            execution = dict(zip(keys, (4242, 'recorded-start', 4242)))
            with self.subTest(keys=keys):
                with _neighbour_on_d6(
                        self.store, _neighbour('DEVELOPER_UNAVAILABLE', execution)):
                    with mock.patch.object(rec, '_pid_status', return_value='ALIVE'):
                        self.assertEqual(
                            rec._d6_process_status(self.store, EXECUTOR), 'ALIVE')
                    with mock.patch.object(rec, '_pid_status', return_value='UNKNOWN'):
                        self.assertEqual(
                            rec._d6_process_status(self.store, EXECUTOR), 'UNKNOWN')
                        self._refused()
                self.assertEqual(self._claim()['state'], 'UNKNOWN')

    def test_a_gw_agent_record_in_another_state_keeps_its_main_answer(self):
        for state, expected in (
                ('DEVELOPER_PENDING', 'UNKNOWN'),
                ('DEVELOPER_DISPATCHING', 'UNKNOWN'),
                ('DEVELOPER_STARTING', 'UNKNOWN'),
                ('DEVELOPER_OUTCOME_UNKNOWN', 'UNKNOWN'),
                ('DEVELOPER_RESPONDED', 'NONE'),
                ('DEVELOPER_OUTPUT_REJECTED', 'NONE')):
            with self.subTest(state=state):
                with _neighbour_on_d6(
                        self.store, _neighbour(state, {'status': 'FAILED'})):
                    self.assertEqual(rec._d6_process_status(self.store, EXECUTOR), expected)
                    if expected == 'UNKNOWN':
                        self._refused()
                self.assertEqual(self._claim()['state'], 'UNKNOWN')

    def test_gw_agent_unavailable_with_an_unreadable_execution_stays_unknown(self):
        for execution in ('UNKNOWN', ['status'], {'pid': None}, {'child_pid': 4242}):
            with self.subTest(execution=execution):
                self.setUp()
                with _neighbour_on_d6(
                        self.store, _neighbour('DEVELOPER_UNAVAILABLE', execution)):
                    self.assertEqual(rec._d6_process_status(self.store, EXECUTOR), 'UNKNOWN')
                    self._refused()
                self.assertEqual(self._claim()['state'], 'UNKNOWN')

    def test_an_unreadable_record_stays_unknown(self):
        with _unreadable_neighbour_on_d6(self.store):
            self.assertEqual(rec._d6_process_status(self.store, EXECUTOR), 'UNKNOWN')
            self._refused()
        self.assertEqual(self._claim()['state'], 'UNKNOWN')

    def test_the_2418_exemption_is_unchanged(self):
        with _neighbour_on_d6(
                self.store, _neighbour('DEVELOPER_UNAVAILABLE', None, profile=None)):
            self.assertEqual(rec._d6_process_status(self.store, EXECUTOR), 'NONE')
            result = self._recover()
        self.assertTrue(result['recovered'])
        self.assertEqual(self._claim()['state'], 'CLAIMED')


if __name__ == '__main__':
    unittest.main()
