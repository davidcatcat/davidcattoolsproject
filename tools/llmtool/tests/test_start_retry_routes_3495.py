"""#3495 Slice B1: store and dispatch gate accept AGY and gw-agent start-retry writes.

Design: docs/design/start-failure-retry-2188.md (#3495 Slice B1).
What runs for real: worker_dispatch.task_store_attempts,
worker_dispatch._start_retry_valid, worker_dispatch.authorize_task_store_change,
task_store._check_start_failures_write, task_store._validate_start_failures, and
start_failure.agy_classify / gw_agent_classify / classify.
What is injected: worker_dispatch.evaluate and the live D6 probe.
Test data (Owner #763 A): plain English prose and SHA digests only.
"""

import copy
import hashlib
import unittest
from unittest.mock import patch

from llmtool import task_store
from llmtool import worker_dispatch
from llmtool.errors import LLMToolError


def _sha1(text):
    return hashlib.sha1(text.encode('utf-8')).hexdigest()


def _sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


D6 = 'executor-start-retry-b1'
SOURCE = _sha1('start retry b1 fixture head')
CONTRACT = _sha256('start retry b1 fixture contract')
POLICY_SHA = _sha256('start retry b1 fixture policy')
RECORD_SHA = _sha256('start retry b1 fixture record')
TASK_ID = '1' * 32
RUN_ID = '2' * 32
PM_SESSION = 'pm-start-retry-b1'
WRITE = 'src/module.py'
READ = ['src/context.py', WRITE]
ACCEPTANCE = ['The module handles the start-retry gate.']
EGRESS = 'Plain project prose only.'


def _clean_probe(source_sha, write_paths=None):
    return source_sha == SOURCE and write_paths == [WRITE]


def _dirty_probe(source_sha, write_paths=None):
    return False


def _raising_probe(source_sha, write_paths=None):
    raise OSError('fixture probe failure')


def _evaluate_allowed(worker_key, owner_assignment_ref=None, task_id=None):
    return worker_dispatch.PolicyDecision(
        worker_key, True, 'OWNER_POLICY_ALLOWED', POLICY_SHA)


def _evaluate_paused(worker_key, owner_assignment_ref=None, task_id=None):
    return worker_dispatch.PolicyDecision(
        worker_key, False, 'OWNER_PAUSED', POLICY_SHA)


def _failed_developer(profile, *, assignment_id='a' * 32, session_id='dev-first',
                      state=None, error_code=None, execution=None):
    if state is None:
        state = 'DEVELOPER_UNAVAILABLE' if profile == 'gw-agent' else 'BLOCKED'
    if error_code is None:
        error_code = {
            'claude': 'CLAUDE_CONFIG_INVALID',
            'agy': 'AGY_CONFIG_INVALID',
            'gw-agent': 'DEVELOPER_GW_AGENT_CONFIG_INVALID',
        }[profile]
    return {
        'assignment_id': assignment_id,
        'selection_source': 'PM',
        'state': state,
        'provider_profile': profile,
        'provider_type': f'{profile}-cli',
        'model': f'{profile}-test-1',
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'session_id': session_id,
        'source_sha': SOURCE,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': list(READ),
        'write_paths': [WRITE],
        'acceptance': list(ACCEPTANCE),
        'egress_basis': EGRESS,
        'artifact': None,
        'artifact_sha256': None,
        'usage': None,
        'error_code': error_code,
        'execution': execution,
        'owner_assignment_ref': None,
        'executor_task_id': D6,
    }


def _pending_developer(profile, *, assignment_id='b' * 32, session_id='dev-retry-1'):
    return {
        'assignment_id': assignment_id,
        'selection_source': 'PM',
        'state': 'DEVELOPER_PENDING',
        'provider_profile': profile,
        'provider_type': None,
        'model': None,
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'session_id': session_id,
        'source_sha': SOURCE,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': list(READ),
        'write_paths': [WRITE],
        'acceptance': list(ACCEPTANCE),
        'egress_basis': EGRESS,
        'artifact': None,
        'artifact_sha256': None,
        'usage': None,
        'error_code': None,
        'execution': None,
        'owner_assignment_ref': None,
        'executor_task_id': D6,
    }


def _archive_entry(failed_dev, retry_assignment_id, *, record_sha256=RECORD_SHA):
    return {
        'failed_developer': copy.deepcopy(failed_dev),
        'record_sha256': record_sha256,
        'retry_assignment_id': retry_assignment_id,
        'd6_head': SOURCE,
        'retried_at': '2026-12-05T12:00:00Z',
        'pm_session_id': PM_SESSION,
    }


def _task_record(developer, *, start_failures=None, dispatch_audit=None):
    record = {
        'schema_version': 2,
        'task_id': TASK_ID,
        'run_id': RUN_ID,
        'pm_session_id': PM_SESSION,
        'state': 'PM_RESPONDED',
        'task_binding': {'task_id': TASK_ID, 'contract_digest': CONTRACT},
        'developer': developer,
        'completion': {
            'state': 'WAITING_EXECUTOR',
            'executor_task_id': D6,
            'evidence': {'source_sha': SOURCE, 'result_head': None},
        },
        'record_sha256': RECORD_SHA,
    }
    if start_failures is not None:
        record['start_failures'] = start_failures
    if dispatch_audit is not None:
        record['dispatch_audit'] = dispatch_audit
    return record


def _retry_payload(profile, *, old_overrides=None, new_overrides=None,
                   record_overrides=None, expected_overrides=None,
                   changes_overrides=None):
    old_dev = _failed_developer(profile)
    if old_overrides:
        old_dev.update(old_overrides)
    new_dev = _pending_developer(profile)
    if new_overrides:
        new_dev.update(new_overrides)
    current = _task_record(old_dev)
    if record_overrides:
        current.update(record_overrides)
    entry = _archive_entry(old_dev, new_dev['assignment_id'])
    changes = {
        'developer': new_dev,
        'start_failures': list(current.get('start_failures', [])) + [entry],
    }
    if changes_overrides:
        changes.update(changes_overrides)
    expected = {
        'developer': copy.deepcopy(old_dev),
        'completion': copy.deepcopy(current['completion']),
    }
    if expected_overrides:
        expected.update(expected_overrides)
    return current, changes, expected


def _audit_entry(worker_key, *, action='START_RETRY', decision='ALLOWED', index=1):
    return {
        'attempt_id': f'{index:032x}',
        'worker_key': worker_key,
        'action': action,
        'decision': decision,
        'reason_code': 'OWNER_POLICY_ALLOWED' if decision == 'ALLOWED' else 'OWNER_PAUSED',
        'policy_sha256': POLICY_SHA,
        'at': '2026-12-05T12:00:00Z',
    }


class StartRetryRoutesGateAndStoreTests(unittest.TestCase):
    ROUTES = (('agy', 'agy'), ('gw-agent', 'gw-agent'))

    def _assert_store_refusal(self, code, fn, *args, **kwargs):
        with self.assertRaises(LLMToolError) as raised:
            fn(*args, **kwargs)
        self.assertEqual(
            getattr(raised.exception, 'task_store_error_code', None),
            code,
            str(raised.exception),
        )

    def test_item_1_valid_start_retry_accepted_with_route_worker_key(self):
        for profile, expected_worker in self.ROUTES:
            with self.subTest(profile=profile):
                current, changes, expected = _retry_payload(profile)
                self.assertEqual(
                    worker_dispatch.task_store_attempts(current, changes),
                    [(expected_worker, 'START_RETRY')],
                )
                with patch.object(worker_dispatch, 'evaluate', side_effect=_evaluate_allowed):
                    denial = worker_dispatch.authorize_task_store_change(
                        current, changes, expected, d6_unchanged=_clean_probe)
                self.assertIsNone(denial)
                audit = current['dispatch_audit']
                self.assertEqual(len(audit), 1)
                self.assertEqual(audit[0]['worker_key'], expected_worker)
                self.assertEqual(audit[0]['action'], 'START_RETRY')
                self.assertEqual(audit[0]['decision'], 'ALLOWED')
                self.assertEqual(audit[0]['assignment_id'], changes['developer']['assignment_id'])

                # TaskStore write check and record validator accept the transition.
                task_store._check_start_failures_write(current, changes)
                updated = dict(current, **changes)
                task_store._validate_start_failures(updated)

    def test_item_1_gw_agent_recovery_without_start_failures_is_preserved(self):
        old_dev = _failed_developer(
            'gw-agent', error_code='DEVELOPER_GW_AGENT_TIMEOUT')
        new_dev = dict(old_dev, state='DEVELOPER_PENDING', error_code=None)
        current = _task_record(old_dev)
        changes = {'developer': new_dev}
        self.assertEqual(
            worker_dispatch.task_store_attempts(current, changes),
            [('gw-agent', 'RECOVERY')],
        )

    def test_item_1_agy_reassign_without_start_failures_is_preserved(self):
        current, changes, expected = _retry_payload(
            'agy', old_overrides={'error_code': 'AGY_DISPATCH_DENIED'})
        changes_without_start_failures = {'developer': changes['developer']}
        self.assertEqual(
            worker_dispatch.task_store_attempts(current, changes_without_start_failures),
            [('agy', 'REASSIGN')],
        )
        with patch.object(worker_dispatch, 'evaluate', side_effect=_evaluate_allowed):
            denial = worker_dispatch.authorize_task_store_change(
                current, changes_without_start_failures, expected, d6_unchanged=_clean_probe)
        self.assertIsInstance(denial, worker_dispatch.WorkerDispatchDenied)
        self.assertEqual(denial.dispatch_code, 'WORKER_REASSIGN_PRECONDITION')

    def test_item_2_cross_route_presentation_is_refused(self):
        # A new developer claiming another route's profile is refused.
        cross_cases = (
            ('agy', 'claude'),
            ('agy', 'gw-agent'),
            ('gw-agent', 'claude'),
            ('gw-agent', 'agy'),
            ('claude', 'agy'),
            ('claude', 'gw-agent'),
        )
        for old_profile, new_profile in cross_cases:
            with self.subTest(old_profile=old_profile, new_profile=new_profile):
                current, changes, expected = _retry_payload(
                    old_profile, new_overrides={'provider_profile': new_profile})
                with patch.object(worker_dispatch, 'evaluate', side_effect=_evaluate_allowed):
                    denial = worker_dispatch.authorize_task_store_change(
                        current, changes, expected, d6_unchanged=_clean_probe)
                self.assertIsInstance(denial, worker_dispatch.WorkerDispatchDenied)
                self.assertEqual(denial.dispatch_code, 'WORKER_START_RETRY_PRECONDITION')

        # Direct _start_retry_valid check with another route's worker_key refuses.
        for profile, wrong_worker in (('agy', 'claude-developer'),
                                      ('agy', 'gw-agent'),
                                      ('gw-agent', 'claude-developer'),
                                      ('gw-agent', 'agy')):
            with self.subTest(profile=profile, wrong_worker=wrong_worker):
                current, changes, expected = _retry_payload(profile)
                self.assertFalse(worker_dispatch._start_retry_valid(
                    current, changes, expected,
                    current['developer'], changes['developer'],
                    d6_unchanged=_clean_probe, worker_key=wrong_worker))

        # A record carrying another route's pre-spawn error code is refused.
        wrong_codes = (
            ('agy', 'CLAUDE_CONFIG_INVALID'),
            ('agy', 'DEVELOPER_GW_AGENT_CONFIG_INVALID'),
            ('gw-agent', 'AGY_CONFIG_INVALID'),
            ('gw-agent', 'CLAUDE_CONFIG_INVALID'),
        )
        for profile, wrong_code in wrong_codes:
            with self.subTest(profile=profile, wrong_code=wrong_code):
                current, changes, expected = _retry_payload(
                    profile, old_overrides={'error_code': wrong_code})
                with patch.object(worker_dispatch, 'evaluate', side_effect=_evaluate_allowed):
                    denial = worker_dispatch.authorize_task_store_change(
                        current, changes, expected, d6_unchanged=_clean_probe)
                self.assertIsInstance(denial, worker_dispatch.WorkerDispatchDenied)
                self.assertEqual(denial.dispatch_code, 'WORKER_START_RETRY_PRECONDITION')

        # Wrong pre-spawn state for the route does not match START_RETRY and is refused.
        for profile, wrong_state in (('agy', 'DEVELOPER_UNAVAILABLE'),
                                     ('gw-agent', 'BLOCKED')):
            with self.subTest(profile=profile, wrong_state=wrong_state):
                current, changes, expected = _retry_payload(
                    profile, old_overrides={'state': wrong_state})
                with patch.object(worker_dispatch, 'evaluate', side_effect=_evaluate_allowed):
                    denial = worker_dispatch.authorize_task_store_change(
                        current, changes, expected, d6_unchanged=_clean_probe)
                self.assertIsInstance(denial, worker_dispatch.WorkerDispatchDenied)
                self.assertEqual(denial.dispatch_code, 'WORKER_REASSIGN_PRECONDITION')

                # TaskStore validator also refuses mismatched (profile, state) or unsupported routes.
                bad_record = _task_record(
                    _pending_developer(profile),
                    start_failures=[_archive_entry(
                        current['developer'], 'b' * 32)])
                self._assert_store_refusal(
                    'START_RETRY_INVALID',
                    task_store._validate_start_failures,
                    bad_record,
                )

        bad_codex_record = _task_record(
            _pending_developer('agy'),
            start_failures=[_archive_entry(
                _failed_developer('agy', error_code='AGY_CONFIG_INVALID') | {'provider_profile': 'codex'},
                'b' * 32)])
        self._assert_store_refusal(
            'START_RETRY_INVALID',
            task_store._validate_start_failures,
            bad_codex_record,
        )

    def test_item_2_record_failing_own_classification_is_refused(self):
        post_spawn_exec = {
            'status': 'BLOCKED',
            'native_session_id': 'native-session-1',
            'process_exit_code': 1,
            'stdout_sha256': _sha256('output'),
            'elapsed_ms': 100,
            'cleanup_status': 'CONFIRMED',
            'usage_source': 'UNKNOWN',
            'source_bytes': None,
            'source_file_count': None,
            'source_manifest_sha256': None,
        }
        cases = {
            'agy': (
                ('post-spawn code', {'old_overrides': {'error_code': 'AGY_TIMEOUT'}}, _clean_probe),
                ('dispatch denied', {'old_overrides': {'error_code': 'AGY_DISPATCH_DENIED'}}, _clean_probe),
                ('native session', {'old_overrides': {'execution': post_spawn_exec}}, _clean_probe),
                ('dirty d6', {}, _dirty_probe),
                ('raising probe', {}, _raising_probe),
                ('reused assignment_id', {'new_overrides': {'assignment_id': 'a' * 32}}, _clean_probe),
                ('changed scope', {'new_overrides': {'write_paths': ['other.py']}}, _clean_probe),
            ),
            'gw-agent': (
                ('post-spawn code', {'old_overrides': {'error_code': 'DEVELOPER_GW_AGENT_TIMEOUT'}}, _clean_probe),
                ('native session', {'old_overrides': {'execution': post_spawn_exec}}, _clean_probe),
                ('dirty d6', {}, _dirty_probe),
                ('raising probe', {}, _raising_probe),
                ('reused assignment_id', {'new_overrides': {'assignment_id': 'a' * 32}}, _clean_probe),
                ('changed scope', {'new_overrides': {'write_paths': ['other.py']}}, _clean_probe),
            ),
        }
        for profile, profile_cases in cases.items():
            for name, kwargs, probe in profile_cases:
                with self.subTest(profile=profile, case=name):
                    current, changes, expected = _retry_payload(profile, **kwargs)
                    with patch.object(worker_dispatch, 'evaluate', side_effect=_evaluate_allowed):
                        denial = worker_dispatch.authorize_task_store_change(
                            current, changes, expected, d6_unchanged=probe)
                    self.assertIsInstance(denial, worker_dispatch.WorkerDispatchDenied)
                    self.assertEqual(denial.dispatch_code, 'WORKER_START_RETRY_PRECONDITION')

    def test_item_2_paused_policy_refuses_owner_paused(self):
        for profile, _worker in self.ROUTES:
            with self.subTest(profile=profile):
                current, changes, expected = _retry_payload(profile)
                with patch.object(worker_dispatch, 'evaluate', side_effect=_evaluate_paused):
                    denial = worker_dispatch.authorize_task_store_change(
                        current, changes, expected, d6_unchanged=_clean_probe)
                self.assertIsInstance(denial, worker_dispatch.WorkerDispatchDenied)
                self.assertEqual(denial.dispatch_code, 'OWNER_PAUSED')

    def test_item_3_shared_per_task_limit_across_all_routes(self):
        # One prior ALLOWED START_RETRY on claude-developer still allows a second on agy or gw-agent.
        for profile, expected_worker in self.ROUTES:
            with self.subTest(second_route=profile):
                prior_failed = _failed_developer(
                    'claude', assignment_id='c' * 32, session_id='dev-prev-1')
                prior_archive = _archive_entry(prior_failed, 'a' * 32)
                current, changes, expected = _retry_payload(
                    profile,
                    record_overrides={
                        'start_failures': [prior_archive],
                        'dispatch_audit': [_audit_entry('claude-developer', index=1)],
                    },
                )
                with patch.object(worker_dispatch, 'evaluate', side_effect=_evaluate_allowed):
                    denial = worker_dispatch.authorize_task_store_change(
                        current, changes, expected, d6_unchanged=_clean_probe)
                self.assertIsNone(denial)
                self.assertEqual(current['dispatch_audit'][-1]['worker_key'], expected_worker)
                task_store._check_start_failures_write(current, changes)
                task_store._validate_start_failures(dict(current, **changes))

        # Two prior ALLOWED START_RETRY entries on any mix of routes refuse any further route.
        prior_mixes = (
            ('claude-developer', 'claude-developer'),
            ('claude-developer', 'agy'),
            ('agy', 'gw-agent'),
            ('gw-agent', 'gw-agent'),
        )
        for w1, w2 in prior_mixes:
            for profile, _worker in self.ROUTES:
                with self.subTest(prior=(w1, w2), next_route=profile):
                    f1 = _failed_developer(
                        'claude' if w1 == 'claude-developer' else w1,
                        assignment_id='c' * 32, session_id='dev-prev-1')
                    f2 = _failed_developer(
                        'claude' if w2 == 'claude-developer' else w2,
                        assignment_id='d' * 32, session_id='dev-prev-2')
                    current, changes, expected = _retry_payload(
                        profile,
                        record_overrides={
                            'start_failures': [
                                _archive_entry(f1, 'd' * 32),
                                _archive_entry(f2, 'a' * 32),
                            ],
                            'dispatch_audit': [
                                _audit_entry(w1, index=1),
                                _audit_entry(w2, index=2),
                            ],
                        },
                    )
                    with patch.object(worker_dispatch, 'evaluate', side_effect=_evaluate_allowed):
                        denial = worker_dispatch.authorize_task_store_change(
                            current, changes, expected, d6_unchanged=_clean_probe)
                    self.assertIsInstance(denial, worker_dispatch.WorkerDispatchDenied)
                    self.assertEqual(denial.dispatch_code, 'WORKER_START_RETRY_LIMIT')

                    self._assert_store_refusal(
                        'START_RETRY_INVALID',
                        task_store._check_start_failures_write,
                        current,
                        changes,
                    )
                    self._assert_store_refusal(
                        'START_RETRY_INVALID',
                        task_store._validate_start_failures,
                        dict(current, **changes),
                    )


if __name__ == '__main__':
    unittest.main()
