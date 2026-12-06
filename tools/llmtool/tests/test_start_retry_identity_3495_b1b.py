"""#3495 Slice B1b: the start-retry identity rule fits the AGY and gw-agent records.

Design: docs/design/start-failure-retry-2188.md (#3495 Slice B1b).

The failed records here use the base developer field sets the delegates write at
this Task's base: ``task_submission_cli.run_task_agy_delegate`` (its AGY record
has ``owner_assignment_ref`` but no ``executor_task_id``) and
``task_submission_cli.run_task_gw_agent_delegate`` (its gw-agent record has
neither ``owner_assignment_ref`` nor ``executor_task_id``). A delegate may add
optional diagnostic fields later; none of those is a start-retry identity field.

What runs for real: worker_dispatch.task_store_attempts,
worker_dispatch._start_retry_valid, worker_dispatch.authorize_task_store_change,
worker_dispatch._start_retry_same_identity and
worker_dispatch._start_retry_executor_bound, plus start_failure.agy_classify /
gw_agent_classify. What is injected: worker_dispatch.evaluate and the live D6
probe. Test data (Owner #763 A): plain English prose and SHA digests only.
"""

import copy
import hashlib
import unittest
from unittest.mock import patch

from llmtool import worker_dispatch


def _sha1(text):
    return hashlib.sha1(text.encode('utf-8')).hexdigest()


def _sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


D6 = 'executor-start-retry-b1b'
SOURCE = _sha1('start retry identity b1b fixture head')
CONTRACT = _sha256('start retry identity b1b fixture contract')
POLICY_SHA = _sha256('start retry identity b1b fixture policy')
RECORD_SHA = _sha256('start retry identity b1b fixture record')
TASK_ID = '1' * 32
RUN_ID = '2' * 32
PM_SESSION = 'pm-start-retry-identity-b1b'
WRITE = 'src/module.py'
READ = ['src/context.py', WRITE]
ACCEPTANCE = ['The module handles the start-retry identity rule.']
EGRESS = 'Plain project prose only.'
CREATED_AT = '2026-12-05T12:00:00Z'
# The delegate's pre-spawn callback: both the callback and its evidence name
# the executor Task (task_submission_cli._direct_result_callback).
CALLBACK = {
    'state': 'WAITING_EXECUTOR',
    'executor_task_id': D6,
    'evidence': {
        'task_id': TASK_ID,
        'run_id': RUN_ID,
        'contract_digest': CONTRACT,
        'executor_task_id': D6,
        'executor_identity': 'start-retry-identity-delegate',
        'executor_session_ref': 'start-retry-identity-callback-session',
        'executor_native_session_id': None,
        'executor_native_session': 'UNKNOWN',
        'execution_mode': 'DIRECT_D6',
        'root': '/nonexistent/start-retry-identity-b1b',
        'common_dir': '/nonexistent/start-retry-identity-b1b/.git',
        'branch': 'feat/start-retry-identity-b1b',
        'source_sha': SOURCE,
        'result_head': None,
        'verification_state': 'NOT_STARTED',
        'test_policy': 'LOCAL',
    },
}

# The base field sets of the delegates at this Task's base. AGY writes
# owner_assignment_ref but not executor_task_id; gw-agent writes neither.
DELEGATE_FIELDS = {
    'agy': frozenset((
        'assignment_id', 'selection_source', 'state', 'provider_profile',
        'provider_type', 'model', 'backend_session_semantics', 'session_id',
        'source_sha', 'source_sha_binding', 'read_paths', 'write_paths',
        'acceptance', 'context_sha256', 'egress_basis', 'input_bytes',
        'max_tokens', 'artifact_format', 'artifact', 'artifact_sha256', 'usage',
        'error_code', 'execution', 'created_at', 'owner_assignment_ref',
        'timeout_seconds', 'quota_basis', 'direct_result_callback',
        'model_provenance',
    )),
    'gw-agent': frozenset((
        'assignment_id', 'selection_source', 'state', 'provider_profile',
        'provider_type', 'model', 'backend_session_semantics', 'session_id',
        'source_sha', 'source_sha_binding', 'read_paths', 'write_paths',
        'acceptance', 'context_sha256', 'egress_basis', 'input_bytes',
        'max_tokens', 'artifact_format', 'artifact', 'artifact_sha256', 'usage',
        'error_code', 'execution', 'created_at', 'timeout_seconds',
        'direct_result_callback', 'data_class', 'quota_basis',
        'model_provenance',
    )),
}


def _clean_probe(source_sha, write_paths=None):
    return source_sha == SOURCE and write_paths == [WRITE]


def _evaluate_allowed(worker_key, owner_assignment_ref=None, task_id=None):
    return worker_dispatch.PolicyDecision(
        worker_key, True, 'OWNER_POLICY_ALLOWED', POLICY_SHA)


def _agy_failed_developer(*, assignment_id='a' * 32, session_id='agy-first'):
    # Field set of run_task_agy_delegate's developer after its pre-spawn refusal.
    return {
        'assignment_id': assignment_id,
        'selection_source': 'PM',
        'state': 'BLOCKED',
        'provider_profile': 'agy',
        'provider_type': 'agy-cli',
        'model': 'agy-test-1',
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'session_id': session_id,
        'source_sha': SOURCE,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': list(READ),
        'write_paths': [WRITE],
        'acceptance': list(ACCEPTANCE),
        'context_sha256': _sha256('agy fixture prompt'),
        'egress_basis': EGRESS,
        'input_bytes': 100,
        'max_tokens': None,
        'artifact_format': 'unified_diff',
        'artifact': None,
        'artifact_sha256': None,
        'usage': None,
        'error_code': 'AGY_CONFIG_INVALID',
        'execution': None,
        'created_at': CREATED_AT,
        'owner_assignment_ref': None,
        'timeout_seconds': 600,
        'quota_basis': None,
        'direct_result_callback': dict(CALLBACK),
        'model_provenance': {
            'requested_model': 'agy-test-1',
            'resolved_model': 'agy-test-1',
            'model_source': 'repo_default',
            'model_family': 'other',
            'provider_model': None,
        },
    }


def _gw_agent_failed_developer(*, assignment_id='a' * 32, session_id='gw-agent-first'):
    # Field set of run_task_gw_agent_delegate's developer after its pre-spawn refusal.
    return {
        'assignment_id': assignment_id,
        'selection_source': 'PM',
        'state': 'DEVELOPER_UNAVAILABLE',
        'provider_profile': 'gw-agent',
        'provider_type': 'gw-agent-cli',
        'model': 'gw-agent-test-1',
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'session_id': session_id,
        'source_sha': SOURCE,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': list(READ),
        'write_paths': [WRITE],
        'acceptance': list(ACCEPTANCE),
        'context_sha256': _sha256('gw-agent fixture prompt'),
        'egress_basis': EGRESS,
        'input_bytes': 100,
        'max_tokens': None,
        'artifact_format': 'unified_diff',
        'artifact': None,
        'artifact_sha256': None,
        'usage': None,
        'error_code': 'DEVELOPER_GW_AGENT_CONFIG_INVALID',
        'execution': None,
        'created_at': CREATED_AT,
        'timeout_seconds': 600,
        'direct_result_callback': dict(CALLBACK),
        'data_class': 'synthetic',
        'quota_basis': None,
        'model_provenance': {
            'requested_model': 'gw-agent-test-1',
            'resolved_model': 'gw-agent-test-1',
            'model_source': 'repo_default',
            'model_family': 'other',
            'provider_model': None,
        },
    }


_FAILED_BUILDERS = {
    'agy': _agy_failed_developer,
    'gw-agent': _gw_agent_failed_developer,
}


def _failed_developer(profile):
    return _FAILED_BUILDERS[profile]()


def _retry_developer(failed, *, assignment_id='b' * 32):
    """A fresh PENDING assignment that keeps the delegate's own field set."""
    value = copy.deepcopy(failed)
    value.update(
        assignment_id=assignment_id,
        session_id=failed['provider_profile'] + '-retry-1',
        state='DEVELOPER_PENDING',
        provider_type=None,
        model=None,
        artifact=None,
        artifact_sha256=None,
        usage=None,
        error_code=None,
        execution=None,
    )
    return value


def _archive_entry(failed, retry):
    return {
        'failed_developer': copy.deepcopy(failed),
        'record_sha256': RECORD_SHA,
        'retry_assignment_id': retry['assignment_id'],
        'd6_head': SOURCE,
        'retried_at': CREATED_AT,
        'pm_session_id': PM_SESSION,
    }


def _task_record(failed, *, start_failures=None, dispatch_audit=None):
    record = {
        'schema_version': 2,
        'task_id': TASK_ID,
        'run_id': RUN_ID,
        'pm_session_id': PM_SESSION,
        'state': 'PM_RESPONDED',
        'task_binding': {'task_id': TASK_ID, 'contract_digest': CONTRACT},
        'developer': failed,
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


def _payload(profile, *, old_overrides=None, new_overrides=None,
             record_overrides=None, changes_overrides=None):
    failed = _failed_developer(profile)
    if old_overrides:
        failed.update(old_overrides)
    retry = _retry_developer(failed)
    if new_overrides:
        retry.update(new_overrides)
    current = _task_record(failed)
    if record_overrides:
        current.update(record_overrides)
    changes = {
        'developer': retry,
        'start_failures': list(current.get('start_failures', [])) + [
            _archive_entry(failed, retry)],
    }
    if changes_overrides:
        changes.update(changes_overrides)
    expected = {
        'developer': copy.deepcopy(failed),
        'completion': copy.deepcopy(current['completion']),
    }
    return current, changes, expected


class StartRetryIdentityTests(unittest.TestCase):
    ROUTES = ('agy', 'gw-agent')

    def _authorize(self, current, changes, expected):
        with patch.object(worker_dispatch, 'evaluate', side_effect=_evaluate_allowed):
            return worker_dispatch.authorize_task_store_change(
                current, changes, expected, d6_unchanged=_clean_probe)

    def _assert_precondition(self, current, changes, expected):
        denial = self._authorize(current, changes, expected)
        self.assertIsInstance(denial, worker_dispatch.WorkerDispatchDenied)
        self.assertEqual(denial.dispatch_code, 'WORKER_START_RETRY_PRECONDITION')
        entry = current['dispatch_audit'][-1]
        self.assertEqual((entry['action'], entry['decision'], entry['reason_code']),
                         ('START_RETRY', 'BLOCKED', 'WORKER_START_RETRY_PRECONDITION'))

    def test_delegate_field_sets_are_admitted_per_route(self):
        for profile in self.ROUTES:
            with self.subTest(profile=profile):
                current, changes, expected = _payload(profile)
                failed = current['developer']
                # The fixture is exactly the delegate's base field set.
                self.assertEqual(set(failed), set(DELEGATE_FIELDS[profile]))
                self.assertNotIn('executor_task_id', failed)
                self.assertNotEqual('owner_assignment_ref' in failed,
                                    profile == 'gw-agent')
                self.assertEqual(
                    worker_dispatch.task_store_attempts(current, changes),
                    [(profile, 'START_RETRY')],
                )
                self.assertEqual(
                    failed['direct_result_callback']['executor_task_id'], D6)
                self.assertEqual(
                    failed['direct_result_callback']['evidence']['executor_task_id'], D6)
                self.assertIsNone(self._authorize(current, changes, expected))
                entry = current['dispatch_audit'][-1]
                self.assertEqual(
                    (entry['worker_key'], entry['action'], entry['decision']),
                    (profile, 'START_RETRY', 'ALLOWED'),
                )

    def test_field_present_in_only_one_record_is_refused(self):
        # executor_task_id is absent from both delegate records; adding it to the
        # new record only is a present-in-one field and is refused.
        for profile in self.ROUTES:
            with self.subTest(profile=profile, case='new only'):
                current, changes, expected = _payload(
                    profile, new_overrides={'executor_task_id': D6})
                self._assert_precondition(current, changes, expected)

        # The same field present in the failed record only is refused too.
        for profile in self.ROUTES:
            with self.subTest(profile=profile, case='old only'):
                current, changes, expected = _payload(
                    profile, old_overrides={'executor_task_id': D6})
                del changes['developer']['executor_task_id']
                self._assert_precondition(current, changes, expected)

        # owner_assignment_ref is written by AGY but not by gw-agent.
        current, changes, expected = _payload(
            'gw-agent', new_overrides={'owner_assignment_ref': None})
        self._assert_precondition(current, changes, expected)
        current, changes, expected = _payload('agy')
        del changes['developer']['owner_assignment_ref']
        self._assert_precondition(current, changes, expected)

    def test_cross_route_presentation_is_refused(self):
        for old_profile, new_profile in (
                ('agy', 'gw-agent'), ('agy', 'claude'),
                ('gw-agent', 'agy'), ('gw-agent', 'claude')):
            with self.subTest(old_profile=old_profile, new_profile=new_profile):
                current, changes, expected = _payload(
                    old_profile, new_overrides={'provider_profile': new_profile})
                self._assert_precondition(current, changes, expected)

        for profile, wrong_worker in (
                ('agy', 'gw-agent'), ('gw-agent', 'agy')):
            with self.subTest(profile=profile, wrong_worker=wrong_worker):
                current, changes, expected = _payload(profile)
                self.assertFalse(worker_dispatch._start_retry_valid(
                    current, changes, expected,
                    current['developer'], changes['developer'],
                    d6_unchanged=_clean_probe, worker_key=wrong_worker))

    def test_changing_the_completion_executor_task_is_refused_per_route(self):
        for profile in self.ROUTES:
            with self.subTest(profile=profile, case='expected completion'):
                current, changes, expected = _payload(profile)
                expected['completion'] = dict(
                    expected['completion'], executor_task_id='other-executor')
                self._assert_precondition(current, changes, expected)

            with self.subTest(profile=profile, case='changed completion'):
                current, changes, expected = _payload(profile)
                changes['completion'] = dict(
                    current['completion'], executor_task_id='other-executor')
                self._assert_precondition(current, changes, expected)

            with self.subTest(profile=profile, case='record names another executor'):
                current, changes, expected = _payload(
                    profile, old_overrides={'executor_task_id': 'other-executor'})
                self._assert_precondition(current, changes, expected)

    def test_changed_callback_executor_task_is_refused_per_route(self):
        for profile in self.ROUTES:
            with self.subTest(profile=profile, case='new callback'):
                current, changes, expected = _payload(profile)
                changes['developer']['direct_result_callback'][
                    'executor_task_id'] = 'other-executor'
                self._assert_precondition(current, changes, expected)

            with self.subTest(profile=profile, case='new callback evidence'):
                current, changes, expected = _payload(profile)
                changes['developer']['direct_result_callback']['evidence'][
                    'executor_task_id'] = 'other-executor'
                self._assert_precondition(current, changes, expected)

            with self.subTest(profile=profile, case='failed callback'):
                current, changes, expected = _payload(
                    profile,
                    old_overrides={'direct_result_callback': dict(
                        CALLBACK, executor_task_id='other-executor')})
                self._assert_precondition(current, changes, expected)

            with self.subTest(profile=profile, case='failed callback evidence'):
                current, changes, expected = _payload(
                    profile,
                    old_overrides={'direct_result_callback': dict(
                        CALLBACK,
                        evidence=dict(CALLBACK['evidence'],
                                      executor_task_id='other-executor'))})
                self._assert_precondition(current, changes, expected)

    def test_per_task_retry_limit_is_unchanged(self):
        self.assertEqual(worker_dispatch.MAX_START_RETRIES_PER_TASK, 2)
        # #3662: the allowance is read from the true start-failure archive; a
        # well-formed ALLOWED audit entry alone no longer counts (an
        # account-side retry leaves no archive). Two true archive entries still
        # reach the unchanged per-Task limit.
        for profile in self.ROUTES:
            with self.subTest(profile=profile):
                failed = _failed_developer(profile)
                stored = [
                    {'failed_developer': failed, 'record_sha256': RECORD_SHA,
                     'retry_assignment_id': '1' * 32, 'd6_head': SOURCE,
                     'retried_at': CREATED_AT, 'pm_session_id': PM_SESSION},
                    {'failed_developer': failed, 'record_sha256': RECORD_SHA,
                     'retry_assignment_id': '2' * 32, 'd6_head': SOURCE,
                     'retried_at': CREATED_AT, 'pm_session_id': PM_SESSION},
                ]
                current, changes, expected = _payload(
                    profile, record_overrides={'start_failures': stored})
                denial = self._authorize(current, changes, expected)
                self.assertIsInstance(denial, worker_dispatch.WorkerDispatchDenied)
                self.assertEqual(denial.dispatch_code, 'WORKER_START_RETRY_LIMIT')


if __name__ == '__main__':
    unittest.main()
