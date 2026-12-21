"""#1019: a local gw-agent wiring/session refusal is not a provider outage."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from llmtool.errors import LLMToolError
from llmtool.gw_agent_callsite import SessionCallSite
from llmtool.gw_agent_wiring import (
    WiringRefused,
    check_resumed_session,
    check_scope,
    open_locked_home,
    plan_run,
)
from llmtool.task_store import TaskStore
from llmtool import task_submission_cli as cli
from llmtool import worker_availability as wa
from llmtool import worker_dispatch

import review_trust_fixture
import worker_policy_fixture


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


EXECUTOR_ID = 'e' * 32
TASK_ID = 'a' * 32
WIRING = 'llmtool.gw_agent_wiring.'
CALLSITE = 'llmtool.gw_agent_callsite.'
LOCAL_NAMES = ('SESSION_UNAVAILABLE', 'SESSION_EXISTS', 'SESSION_HOME_UNSAFE',
               'SESSION_BINDING_FAILED')
OUTAGE_CODES = (
    'DEVELOPER_GW_AGENT_HTTP_500',
    'DEVELOPER_GW_AGENT_MODEL_ERROR_HTTP_503',
    'DEVELOPER_GW_AGENT_TIMEOUT',
    'GW_AGENT_CONNECTION_FAILED',
    'GW_AGENT_NETWORK_ERROR',
    'GW_AGENT_TRANSPORT_ERROR',
    'GW_AGENT_GATEWAY_STALE',
    'GW_AGENT_UNAVAILABLE',
    'DEVELOPER_GW_AGENT_UNAVAILABLE',
    'GW_AGENT_GATEWAY_UNAVAILABLE',
)


class _ScanStore:
    """A real TaskStore sidecar plus one synthetic failed Developer record."""

    def __init__(self, root, store, developer):
        self.root = root
        self.store = store
        self.developer = developer

    def get_worker_observations(self):
        return self.store.get_worker_observations()

    def record_worker_observation(self, **observation):
        return self.store.record_worker_observation(**observation)

    def task_ids(self):
        return [TASK_ID]

    def get(self, _task_id):
        return {'developer': self.developer}


class _Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'tasks'
        worker_policy_fixture.install(self)
        self.store = TaskStore(self.root)
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        allowed = worker_dispatch.PolicyDecision(
            'gw-agent', True, 'OWNER_POLICY_ALLOWED', '0' * 64)
        policy = patch.object(worker_dispatch, 'evaluate', return_value=allowed)
        policy.start()
        self.addCleanup(policy.stop)

    def refused(self, action):
        with self.assertRaises(WiringRefused) as caught:
            action()
        return caught.exception

    def assert_no_hold(self, refusal):
        self.assertEqual(wa.classify_gw_agent_failure(refusal.code), 'unknown')
        self.assertEqual(wa.classify_gw_agent_failure(
            refusal.code, exception=refusal), 'unknown')
        for result in (
                wa.record_gw_agent_failure(
                    self.store, error_code=refusal.code, exception=refusal,
                    now=self.now),
                wa.record_gw_agent_failure(
                    self.store, refusal.code, now=self.now)):
            self.assertEqual(result['failure_class'], 'unknown')
            self.assertEqual(result['action'], 'NONE')
        self.assertFalse((self.root / '.worker-availability.json').exists())
        self.assertIsNone(wa.gw_agent_refusal(self.store, now=self.now))


class WiringRefusalTests(_Base):
    def test_missing_data_class_refusal_does_not_hold_the_route(self):
        with patch(WIRING + 'session_binding_exists', return_value=False):
            refusal = self.refused(lambda: plan_run(
                object(), executor_task_id=EXECUTOR_ID, task_id=TASK_ID,
                repair_excerpt=None, data_class=None))
        self.assertEqual(refusal.code, 'DEVELOPER_GW_AGENT_SESSION_UNAVAILABLE')
        self.assert_no_hold(refusal)

    def test_session_exists_refusal_does_not_hold_the_route(self):
        with patch(WIRING + 'session_binding_exists', return_value=True), \
                patch(WIRING + 'read_session_binding',
                      return_value={'root_task_id': TASK_ID}):
            refusal = self.refused(lambda: plan_run(
                object(), executor_task_id=EXECUTOR_ID, task_id=TASK_ID,
                repair_excerpt=None, data_class='synthetic'))
        self.assertEqual(refusal.code, 'DEVELOPER_GW_AGENT_SESSION_EXISTS')
        self.assert_no_hold(refusal)

    def test_scope_and_resumed_session_mismatch_do_not_hold_the_route(self):
        plan = {'resume_session': 'b' * 32}
        for action in (
                lambda: check_scope(plan, 'bound-scope', 'current-scope'),
                lambda: check_resumed_session(plan, 'c' * 32)):
            refusal = self.refused(action)
            self.assertEqual(
                refusal.code, 'DEVELOPER_GW_AGENT_SESSION_UNAVAILABLE')
            self.assert_no_hold(refusal)

    def test_unsafe_home_refusal_does_not_hold_the_route(self):
        with patch(WIRING + 'open_session_home',
                   side_effect=OSError('synthetic')):
            refusal = self.refused(
                lambda: open_locked_home(self.root, EXECUTOR_ID))
        self.assertEqual(refusal.code, 'DEVELOPER_GW_AGENT_SESSION_HOME_UNSAFE')
        self.assert_no_hold(refusal)


class SessionRefusalTests(_Base):
    def test_callsite_unreadable_binding_does_not_hold_the_route(self):
        lock = Mock()
        binding = {'root_task_id': TASK_ID, 'session_id': 'b' * 32,
                   'data_class': 'synthetic'}
        with patch(CALLSITE + 'open_locked_home',
                   return_value=(object(), lock)), \
                patch(WIRING + 'read_session_binding', return_value=binding), \
                patch(CALLSITE + 'read_session_binding',
                      side_effect=OSError('synthetic')):
            with SessionCallSite(
                    self.root, executor_task_id=EXECUTOR_ID, task_id=TASK_ID,
                    repair_excerpt='synthetic finding') as site:
                refusal = self.refused(lambda: site.check_scope({}))
        self.assertEqual(refusal.code, 'DEVELOPER_GW_AGENT_SESSION_UNAVAILABLE')
        lock.release.assert_called_once_with()
        self.assert_no_hold(refusal)

    def test_every_local_code_form_is_unknown(self):
        for prefix in ('DEVELOPER_GW_AGENT_', 'GW_AGENT_'):
            for name in LOCAL_NAMES:
                with self.subTest(code=prefix + name):
                    self.assertEqual(
                        wa.classify_gw_agent_failure(prefix + name), 'unknown')

    def test_probe_session_refusal_records_no_hold(self):
        def call():
            raise WiringRefused('SESSION_UNAVAILABLE')

        report = wa.probe_gw_agent(self.store, now=self.now, call=call)
        self.assertEqual(report['status'], 'FAIL')
        self.assertEqual(report['reason'], 'unknown')
        self.assertEqual(report['tcp'], 'UNKNOWN')
        self.assertFalse((self.root / '.worker-availability.json').exists())
        self.assertIsNone(wa.gw_agent_refusal(self.store, now=self.now))

    def test_stored_session_refusal_record_does_not_hold_the_route(self):
        developer = {
            'provider_profile': 'gw-agent', 'state': 'DEVELOPER_UNAVAILABLE',
            'error_code': 'DEVELOPER_GW_AGENT_SESSION_UNAVAILABLE',
            'created_at': wa._stamp(self.now - timedelta(minutes=1))}
        store = _ScanStore(self.root, self.store, developer)
        self.assertIsNone(wa.gw_agent_refusal(store, now=self.now))


class RealOutageTests(_Base):
    def test_each_outage_code_stays_infrastructure(self):
        for code in OUTAGE_CODES:
            with self.subTest(code=code):
                self.assertEqual(
                    wa.classify_gw_agent_failure(code), 'infrastructure')

    def test_status_and_transport_exceptions_stay_infrastructure(self):
        for status in (500, 502, 503, 504):
            with self.subTest(status=status):
                self.assertEqual(wa.classify_gw_agent_failure(
                    status_code=status), 'infrastructure')
        for error in (TimeoutError(), ConnectionError(), OSError()):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(wa.classify_gw_agent_failure(
                    exception=error), 'infrastructure')

    def test_gateway_outage_code_wins_over_a_local_error_code(self):
        self.assertEqual(wa.classify_gw_agent_failure(
            'DEVELOPER_GW_AGENT_SESSION_UNAVAILABLE',
            gateway_code='UNAVAILABLE'), 'infrastructure')

    def test_each_outage_code_holds_the_route(self):
        for index, code in enumerate(OUTAGE_CODES):
            with self.subTest(code=code):
                # A fresh store per code, so no earlier hold can satisfy this.
                store = TaskStore(self.root.parent / f'tasks-{index}')
                result = wa.record_gw_agent_failure(
                    store, error_code=code, now=self.now)
                self.assertEqual(result['action'], 'INFRASTRUCTURE_PAUSE')
                self.assertEqual(
                    wa.gw_agent_refusal(store, now=self.now),
                    'WORKER_GW_AGENT_UNAVAILABLE')

    def test_stored_outage_record_without_a_hold_still_refuses(self):
        developer = {
            'provider_profile': 'gw-agent', 'state': 'DEVELOPER_UNAVAILABLE',
            'error_code': 'DEVELOPER_GW_AGENT_UNAVAILABLE',
            'created_at': wa._stamp(self.now - timedelta(minutes=1))}
        store = _ScanStore(self.root, self.store, developer)
        self.assertEqual(wa.gw_agent_refusal(store, now=self.now),
                         'WORKER_GW_AGENT_HOLD_UNRECORDED')

    def test_delegate_message_explains_the_unrecorded_hold_only(self):
        developer = {
            'provider_profile': 'gw-agent', 'state': 'DEVELOPER_UNAVAILABLE',
            'error_code': 'DEVELOPER_GW_AGENT_UNAVAILABLE',
            'created_at': wa._stamp(self.now - timedelta(minutes=1))}
        unrecorded = _ScanStore(self.root, self.store, developer)
        self.assertEqual(wa.gw_agent_refusal(unrecorded, now=self.now),
                         'WORKER_GW_AGENT_HOLD_UNRECORDED')
        paused = TaskStore(self.root.parent / 'tasks-other-hold')
        wa.record_gw_agent_failure(
            paused, error_code='GW_AGENT_TIMEOUT', now=self.now)
        self.assertEqual(wa.gw_agent_refusal(paused, now=self.now),
                         'WORKER_GW_AGENT_UNAVAILABLE')
        with patch.object(cli.developer_place_selection, 'check_unpaired',
                          return_value=None), \
                patch('llmtool.gw_agent_sessions.sweep_quietly',
                      return_value=None):
            with self.assertRaises(LLMToolError) as caught:
                cli.run_task_gw_agent_delegate(SimpleNamespace(), store=unrecorded)
            with self.assertRaises(LLMToolError) as other:
                cli.run_task_gw_agent_delegate(SimpleNamespace(), store=paused)
        self.assertEqual(
            str(caught.exception),
            'WORKER_GW_AGENT_HOLD_UNRECORDED: gw-agent dispatch is held; '
            'no Task or D6 write was made. An earlier home LLM run ended with '
            'a failure that is not yet resolved. A passing probe counts for 30 '
            'minutes only; run the probe command llmtool task gw-agent-probe '
            'once and delegate again within that time, and after one successful '
            'home LLM run the hold no longer applies.')
        self.assertEqual(
            str(other.exception),
            'WORKER_GW_AGENT_UNAVAILABLE: gw-agent dispatch is held; '
            'no Task or D6 write was made')


if __name__ == '__main__':
    unittest.main()
