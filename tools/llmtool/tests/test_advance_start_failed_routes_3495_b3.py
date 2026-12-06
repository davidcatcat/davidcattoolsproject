"""#3495 Slice B3: advance and drive read AGY and gw-agent start failures.

Design: docs/design/start-failure-retry-2188.md (#3495 Slice B3).
All records are synthetic; plain prose only (Owner #763 A).
"""
import unittest
from unittest.mock import patch

from llmtool import review_repair, start_failure, task_advance, task_drive

import test_task_advance as advance_fixture

HEAD = advance_fixture.HEAD
REPAIR_TASK = '3' * 32
SOURCE = 'a' * 40
SESSION = 'synthetic-session-0001'


def setUpModule():
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()


def _developer(profile, *, state, error_code, **changes):
    developer = {
        'state': state,
        'provider_profile': profile,
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'error_code': error_code,
        'artifact': None,
        'artifact_sha256': None,
        'usage': None,
        'source_sha': SOURCE,
        'execution': None,
    }
    developer.update(changes)
    return developer


def _repair_record(developer, **record_changes):
    record = {
        'task_id': REPAIR_TASK,
        'state': 'PM_RESPONDED',
        'developer': developer,
        'completion': {
            'executor_task_id': 'executor-1',
            'state': 'WAITING_EXECUTOR',
            'evidence': {'result_head': None},
        },
        'completion_events': [],
        'review_repair_claims': [],
    }
    record.update(record_changes)
    return record


def agy_start_failure(error_code='AGY_CONFIG_INVALID', **dev_changes):
    return _repair_record(_developer(
        'agy', state='BLOCKED', error_code=error_code, **dev_changes))


def gw_agent_start_failure(error_code='DEVELOPER_GW_AGENT_CONFIG_INVALID', **dev_changes):
    return _repair_record(_developer(
        'gw-agent', state='DEVELOPER_UNAVAILABLE', error_code=error_code, **dev_changes))


def agy_blocked_3190():
    return _repair_record(_developer(
        'agy', state='BLOCKED', error_code='AGY_BLOCKED',
        execution={'status': 'DONE', 'cleanup_status': 'CONFIRMED'}))


def claude_quota_stop():
    return _repair_record(_developer(
        'claude', state='BLOCKED', error_code='CLAUDE_QUOTA_EXHAUSTED',
        progress={'state': 'QUOTA_EXHAUSTED', 'head_sha': SOURCE,
                  'changed_files': [], 'unfinished_checks': ['test_repair'],
                  'session_id': SESSION},
        execution={'status': 'BLOCKED', 'native_session_id': SESSION,
                   'cleanup_status': 'CONFIRMED'}))


def claude_status_failure(turns=1):
    return _repair_record(_developer(
        'claude', state='BLOCKED', error_code='CLAUDE_STATUS_FAILED',
        claude_failure_evidence={'is_error': True, 'num_turns': turns},
        execution={'status': 'BLOCKED', 'native_session_id': None,
                   'cleanup_status': 'CONFIRMED'}))


class _AdvanceMixin:
    def _review_parent(self):
        return advance_fixture.base_record(
            review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                    'state': 'DISPATCHED'}],
            review_repair_claims=[{'head_sha': HEAD, 'state': 'DISPATCHED',
                                   'repair_task_id': REPAIR_TASK}])

    def _ec2_parent(self):
        base = advance_fixture.base_record()
        receipt = advance_fixture.remote_receipt(base, result='FAIL', excerpt='failed')
        return advance_fixture.base_record(
            remote_test_outcomes=[],
            remote_test_receipts=[receipt],
            review_repair_claims=[{'head_sha': HEAD, 'state': 'DISPATCHED',
                                   'family': 'pr-17-ec2', 'comment_id': None,
                                   'repair_task_id': REPAIR_TASK}])

    def _make_store(self, parent, repair):
        writes = []

        class Store:
            def get(self, task_id):
                return repair if task_id == REPAIR_TASK else parent

            def compare_and_update(self, *args, **kwargs):
                writes.append((args, kwargs))

        return Store(), writes

    def _advance_review(self, repair):
        parent = self._review_parent()
        store, writes = self._make_store(parent, repair)
        with patch.object(task_advance, '_d6_snapshot',
                          return_value=advance_fixture.d6()), \
             patch.object(task_advance, '_pr_snapshot',
                          return_value=advance_fixture.PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_FAIL', 'findings_count': 1}]):
            result = task_advance.advance(
                task_id=parent['task_id'], store=store, pr_number=17,
                github_get=lambda _path: [],
                repair_review_call=lambda **_kwargs: self.fail('no repair may start'),
                dispatch_review_call=lambda **_kwargs: self.fail('no review may start'))
        self.assertEqual(writes, [])
        return result

    def _plan_review(self, repair):
        parent = self._review_parent()
        store, writes = self._make_store(parent, repair)
        with patch.object(task_advance, '_d6_snapshot',
                          return_value=advance_fixture.d6()), \
             patch.object(task_advance, '_pr_snapshot',
                          return_value=advance_fixture.PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_FAIL', 'findings_count': 1}]):
            result = task_advance.plan_advance(
                task_id=parent['task_id'], store=store, pr_number=17,
                github_get=lambda _path: [])
        self.assertEqual(writes, [])
        return result

    def _drive_review(self, repair):
        parent = self._review_parent()
        store, writes = self._make_store(parent, repair)
        with patch.object(task_advance, '_d6_snapshot',
                          return_value=advance_fixture.d6()), \
             patch.object(task_advance, '_pr_snapshot',
                          return_value=advance_fixture.PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_FAIL', 'findings_count': 1}]):
            result = task_drive.drive(
                task_id=parent['task_id'], store=store, pr_number=17,
                poll_seconds=0,
                github_get=lambda _path: [],
                repair_review_call=lambda **_kwargs: self.fail('no repair may start'),
                dispatch_review_call=lambda **_kwargs: self.fail('no review may start'))
        self.assertEqual(writes, [])
        return result

    def _advance_ec2(self, repair):
        parent = self._ec2_parent()
        store, writes = self._make_store(parent, repair)
        with patch.object(task_advance, '_d6_snapshot',
                          return_value=advance_fixture.d6()), \
             patch.object(task_advance, '_pr_snapshot',
                          return_value=advance_fixture.PR):
            result = task_advance.advance(
                task_id=parent['task_id'], store=store, pr_number=17,
                github_get=lambda _path: [],
                repair_review_call=lambda **_kwargs: self.fail('no repair may start'),
                dispatch_review_call=lambda **_kwargs: self.fail('no review may start'))
        self.assertEqual(writes, [])
        return result

    def _advance_ci(self, repair):
        parent = advance_fixture.base_record(
            review_repair_claims=[{'head_sha': HEAD, 'state': 'DISPATCHED',
                                   'family': 'pr-17-ec2', 'comment_id': None,
                                   'repair_task_id': REPAIR_TASK}])
        store, writes = self._make_store(parent, repair)
        failed_run = {'id': 91, 'name': 'check (Linux 3.14)',
                      'head_sha': HEAD, 'status': 'completed', 'conclusion': 'failure'}

        def github_get(path):
            if path.startswith('commits/') and path.endswith('/check-runs?per_page=100'):
                return {'total_count': 1, 'check_runs': [failed_run]}
            if path == 'check-runs/91':
                return failed_run
            if path.startswith('pulls/') and path.endswith('/files?per_page=100'):
                return [{'filename': 'src/module.py'}]
            return advance_fixture.PR

        with patch.object(task_advance, '_d6_snapshot',
                          return_value=advance_fixture.d6()), \
             patch.object(task_advance, '_pr_snapshot',
                          return_value=advance_fixture.PR):
            result = task_advance.advance(
                task_id=parent['task_id'], store=store, pr_number=17,
                github_get=github_get,
                repair_review_call=lambda **_kwargs: self.fail('no repair may start'),
                dispatch_review_call=lambda **_kwargs: self.fail('no review may start'))
        self.assertEqual(writes, [])
        return result


class AgyAndGwAgentAdvanceStartFailureTests(_AdvanceMixin, unittest.TestCase):
    def _assert_start_failed_stop(self, repair):
        self.assertEqual(task_advance.derive_repair_state(repair), 'START_FAILED')
        self.assertEqual(task_advance.derive_advance_repair_state(repair), 'START_FAILED')

        expected_next = f'llmtool task retry-start {REPAIR_TASK}'
        claude_result = self._advance_review(advance_fixture.start_failed_repair_record())
        self.assertEqual(claude_result['next'], expected_next)
        for result in (
            self._advance_review(repair),
            self._advance_ec2(repair),
            self._advance_ci(repair),
        ):
            self.assertEqual(result['step'], 'DEVELOPER_START_FAILED')
            self.assertEqual(result['codes'], ['DEVELOPER_START_FAILED'])
            self.assertEqual(result['result'], {'repair_task_id': REPAIR_TASK})
            self.assertEqual(result['next'], expected_next)
            self.assertEqual(result['next'], claude_result['next'])

        planned = self._plan_review(repair)
        self.assertEqual(planned['step'], 'DEVELOPER_START_FAILED')
        self.assertEqual(planned['codes'], ['DEVELOPER_START_FAILED'])
        self.assertEqual(planned['result'], {'repair_task_id': REPAIR_TASK})
        self.assertEqual(planned['next'], expected_next)

        driven = self._drive_review(repair)
        self.assertEqual(driven['step'], 'DEVELOPER_START_FAILED')
        self.assertEqual(driven['codes'], ['DEVELOPER_START_FAILED'])
        self.assertEqual(driven['result'], {'repair_task_id': REPAIR_TASK})
        self.assertEqual(driven['next'], expected_next)
        self.assertEqual(driven['steps'], 1)

        store, _ = self._make_store(self._review_parent(), repair)
        self.assertFalse(review_repair._repair_retry_admitted(
            store, {'repair_task_id': REPAIR_TASK}))

    def test_agy_start_failure_stops_at_developer_start_failed(self):
        for code in sorted(start_failure.AGY_START_FAILURE_CODES):
            with self.subTest(code=code):
                self._assert_start_failed_stop(agy_start_failure(error_code=code))

    def test_agy_start_failure_with_confirmed_empty_cleanup_stops(self):
        repair = agy_start_failure(execution={
            'status': 'BLOCKED', 'native_session_id': None,
            'process_exit_code': None, 'stdout_sha256': None,
            'cleanup_status': 'CONFIRMED',
        })
        self._assert_start_failed_stop(repair)

    def test_gw_agent_start_failure_stops_at_developer_start_failed(self):
        for code in (
            'DEVELOPER_GW_AGENT_CONFIG_INVALID',
            'DEVELOPER_GW_AGENT_CREDENTIAL_MISSING',
            'DEVELOPER_GW_AGENT_SESSION_UNAVAILABLE',
            'DEVELOPER_GW_AGENT_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT',
            'DEVELOPER_GW_AGENT_TASK_GOAL_MISSING',
        ):
            with self.subTest(code=code):
                self._assert_start_failed_stop(gw_agent_start_failure(error_code=code))


class RouteIsolationAndFallbackTests(_AdvanceMixin, unittest.TestCase):
    def test_cross_route_codes_are_never_start_failed(self):
        cases = (
            ('agy with claude code',
             agy_start_failure(error_code='CLAUDE_CONFIG_INVALID'),
             'UNKNOWN', 'REPAIR_OUTCOME_UNKNOWN'),
            ('agy with gw-agent code',
             agy_start_failure(error_code='DEVELOPER_GW_AGENT_CONFIG_INVALID'),
             'UNKNOWN', 'REPAIR_OUTCOME_UNKNOWN'),
            ('claude with agy code',
             _repair_record(_developer('claude', state='BLOCKED',
                                       error_code='AGY_CONFIG_INVALID')),
             'UNKNOWN', 'REPAIR_OUTCOME_UNKNOWN'),
            ('claude with gw-agent code',
             _repair_record(_developer('claude', state='BLOCKED',
                                       error_code='DEVELOPER_GW_AGENT_CONFIG_INVALID')),
             'UNKNOWN', 'REPAIR_OUTCOME_UNKNOWN'),
            ('gw-agent with claude code',
             gw_agent_start_failure(error_code='CLAUDE_CONFIG_INVALID'),
             'UNAVAILABLE', 'REPAIR_RETRY'),
            ('gw-agent with agy code',
             gw_agent_start_failure(error_code='AGY_CONFIG_INVALID'),
             'UNAVAILABLE', 'REPAIR_RETRY'),
        )
        for name, repair, expected_state, expected_step in cases:
            with self.subTest(case=name):
                self.assertEqual(task_advance.derive_repair_state(repair), expected_state)
                self.assertEqual(task_advance.derive_advance_repair_state(repair), expected_state)
                if expected_step == 'REPAIR_OUTCOME_UNKNOWN':
                    result = self._advance_review(repair)
                    self.assertEqual(result['step'], expected_step)

    def test_failed_own_route_classification_keeps_main_reading(self):
        for code in ('AGY_TIMEOUT', 'AGY_QUOTA_EXHAUSTED', 'AGY_DISPATCH_DENIED',
                     'AGY_D6_BINDING_CHANGED'):
            with self.subTest(agy_code=code):
                repair = agy_start_failure(error_code=code)
                self.assertEqual(task_advance.derive_repair_state(repair), 'UNKNOWN')
                self.assertEqual(task_advance.derive_advance_repair_state(repair), 'UNKNOWN')
        agy_with_session = agy_start_failure(execution={
            'status': 'BLOCKED', 'native_session_id': '0123456789abcdef',
            'process_exit_code': None, 'stdout_sha256': None,
            'cleanup_status': 'CONFIRMED',
        })
        self.assertEqual(task_advance.derive_repair_state(agy_with_session), 'UNKNOWN')

        for code in ('DEVELOPER_GW_AGENT_TIMEOUT', 'DEVELOPER_GW_AGENT_QUOTA_EXHAUSTED',
                     'DEVELOPER_GW_AGENT_DISPATCH_DENIED', 'DEVELOPER_GW_AGENT_D6_BINDING_CHANGED'):
            with self.subTest(gw_code=code):
                repair = gw_agent_start_failure(error_code=code)
                self.assertEqual(task_advance.derive_repair_state(repair), 'UNAVAILABLE')
                self.assertEqual(task_advance.derive_advance_repair_state(repair), 'UNAVAILABLE')
        gw_blocked = _repair_record(_developer(
            'gw-agent', state='BLOCKED', error_code='DEVELOPER_GW_AGENT_CONFIG_INVALID'))
        self.assertEqual(task_advance.derive_repair_state(gw_blocked), 'UNKNOWN')
        self.assertEqual(task_advance.derive_advance_repair_state(gw_blocked), 'UNKNOWN')

    def test_3190_agy_blocked_keeps_precedence(self):
        repair = agy_blocked_3190()
        self.assertEqual(task_advance.derive_repair_state(repair), 'BLOCKED')
        self.assertEqual(task_advance.derive_advance_repair_state(repair), 'BLOCKED')
        parent = self._review_parent()
        related = {'events': [{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                               'outcome': 'REVIEW_FAIL'}],
                   'repair_claims': [{'head_sha': HEAD, 'state': 'DISPATCHED',
                                      'repair_state': 'BLOCKED'}]}
        self.assertEqual(
            task_advance.decide(parent, advance_fixture.d6(), advance_fixture.PR, related),
            'REPAIR_RETRY')

    def test_claude_and_opencode_readings_unchanged(self):
        claude_start = advance_fixture.start_failed_repair_record()
        self.assertEqual(task_advance.derive_repair_state(claude_start), 'START_FAILED')
        self.assertEqual(task_advance.derive_advance_repair_state(claude_start), 'START_FAILED')

        for repair in (claude_quota_stop(), claude_status_failure(turns=1)):
            self.assertEqual(task_advance.derive_repair_state(repair), 'UNKNOWN')
            self.assertEqual(task_advance.derive_advance_repair_state(repair), 'START_FAILED')
            result = self._advance_review(repair)
            self.assertEqual(result['step'], 'DEVELOPER_START_FAILED')
            self.assertEqual(result['codes'], ['DEVELOPER_START_FAILED'])
            self.assertEqual(result['result'], {'repair_task_id': REPAIR_TASK})
            self.assertEqual(result['next'], f'llmtool task retry-start {REPAIR_TASK}')

        self.assertEqual(
            task_advance.derive_advance_repair_state(claude_status_failure(turns=2)), 'UNKNOWN')

        opencode_unavail = _repair_record(_developer(
            'opencode', state='DEVELOPER_UNAVAILABLE', error_code='OPENCODE_CONFIG_INVALID'))
        self.assertEqual(task_advance.derive_repair_state(opencode_unavail), 'UNAVAILABLE')
        self.assertEqual(task_advance.derive_advance_repair_state(opencode_unavail), 'UNAVAILABLE')

        opencode_blocked = _repair_record(_developer(
            'opencode', state='BLOCKED', error_code='CLAUDE_CONFIG_INVALID'))
        self.assertEqual(task_advance.derive_repair_state(opencode_blocked), 'UNKNOWN')
        self.assertEqual(task_advance.derive_advance_repair_state(opencode_blocked), 'UNKNOWN')


if __name__ == '__main__':
    unittest.main()
