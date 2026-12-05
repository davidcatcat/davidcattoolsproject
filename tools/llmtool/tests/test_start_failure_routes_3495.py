"""#3495 Slice A: per-route start-failure classification for AGY and gw-agent.

Design: docs/design/start-failure-retry-2188.md (#3495 Slice A, not wired).
The D6 probe is injected. All text is plain prose (Owner #763 A).
"""

import unittest

from llmtool import start_failure
from llmtool.errors import LLMToolError

D6 = 'executor-start-retry'
SOURCE = 'a' * 40
HEAD = 'c' * 40
TASK_ID = '2' * 32
TERMINAL_EVENT = {
    'event_id': 'e' * 32,
    'source': 'DIRECT_D6_DEVELOPER',
    'session_id': 'developer-ended:' + 'f' * 32,
    'state': 'PENDING',
}


class Probe:
    """An injected d6_unchanged probe that records its calls."""

    def __init__(self, result=True, error=None):
        self.result, self.error, self.calls = result, error, []

    def __call__(self, source_sha, write_paths=None):
        self.calls.append((source_sha, write_paths))
        if self.error is not None:
            raise self.error
        return self.result


def _base_developer(**overrides):
    developer = {
        'assignment_id': '3' * 32,
        'selection_source': 'PM',
        'state': 'BLOCKED',
        'provider_profile': 'claude',
        'provider_type': 'claude-cli',
        'model': 'claude-test-1',
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'session_id': 'dev-first',
        'source_sha': SOURCE,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': ['src.py'],
        'write_paths': ['src.py'],
        'acceptance': ['the focused test passes'],
        'egress_basis': 'Plain project text.',
        'artifact': None,
        'artifact_sha256': None,
        'usage': None,
        'error_code': 'CLAUDE_CONFIG_INVALID',
        'execution': None,
        'owner_assignment_ref': None,
        'executor_task_id': D6,
    }
    developer.update(overrides)
    return developer


def _record(**developer_overrides):
    return {
        'task_id': TASK_ID,
        'developer': _base_developer(**developer_overrides),
        'completion': {
            'state': 'WAITING_EXECUTOR',
            'executor_task_id': D6,
            'evidence': {'source_sha': SOURCE, 'result_head': None},
        },
    }


def agy_record(**developer_overrides):
    overrides = {
        'provider_profile': 'agy',
        'provider_type': 'agy-cli',
        'model': 'gemini-test-1',
        'state': 'BLOCKED',
        'error_code': 'AGY_CONFIG_INVALID',
    }
    overrides.update(developer_overrides)
    return _record(**overrides)


def gw_agent_record(**developer_overrides):
    overrides = {
        'provider_profile': 'gw-agent',
        'provider_type': 'gw-agent-cli',
        'model': 'gw-test-1',
        'state': 'DEVELOPER_UNAVAILABLE',
        'error_code': 'DEVELOPER_GW_AGENT_CONFIG_INVALID',
    }
    overrides.update(developer_overrides)
    return _record(**overrides)


def _check_3_to_6_suite(test_case, record_builder, checks_fn, classify_fn):
    """Shared assertions that checks 3 to 6 each fail one at a time."""
    # Check 3: no result, progress or diagnosis.
    for field in ('artifact', 'artifact_sha256', 'usage'):
        with test_case.subTest(check=3, set_field=field):
            test_case.assertEqual(
                checks_fn(record_builder(**{field: 'x'})),
                start_failure.Verdict(False, 3),
            )
        with test_case.subTest(check=3, missing_field=field):
            rec = record_builder()
            del rec['developer'][field]
            test_case.assertEqual(checks_fn(rec), start_failure.Verdict(False, 3))
    for field in ('progress', 'no_changes_diagnosis', 'blocked_reason'):
        with test_case.subTest(check=3, present_field=field):
            test_case.assertEqual(
                checks_fn(record_builder(**{field: None})),
                start_failure.Verdict(False, 3),
            )
    test_case.assertEqual(
        checks_fn(record_builder(changed_files=[])),
        start_failure.Verdict(True, None),
    )
    for value in (['src.py'], None, ()):
        with test_case.subTest(check=3, changed_files=value):
            test_case.assertEqual(
                checks_fn(record_builder(changed_files=value)),
                start_failure.Verdict(False, 3),
            )

    # Check 4: no process facts, or confirmed cleanup with none.
    clean_exec = {
        'status': 'BLOCKED',
        'native_session_id': None,
        'process_exit_code': None,
        'stdout_sha256': None,
        'elapsed_ms': 5,
        'cleanup_status': 'CONFIRMED',
        'usage_source': 'UNKNOWN',
        'source_bytes': None,
        'source_file_count': None,
        'source_manifest_sha256': None,
    }
    test_case.assertEqual(
        checks_fn(record_builder(execution=clean_exec)),
        start_failure.Verdict(True, None),
    )
    for name, change in (
        ('native session', {'native_session_id': '0123456789abcdef0123'}),
        ('exit code', {'process_exit_code': 1}),
        ('stdout digest', {'stdout_sha256': 'd' * 64}),
        ('cleanup unknown', {'cleanup_status': 'UNKNOWN'}),
    ):
        with test_case.subTest(check=4, case=name):
            test_case.assertEqual(
                checks_fn(record_builder(execution=dict(clean_exec, **change))),
                start_failure.Verdict(False, 4),
            )
    rec = record_builder()
    del rec['developer']['execution']
    test_case.assertEqual(checks_fn(rec), start_failure.Verdict(False, 4))

    # Check 5: waiting for executor with no result and nothing later started.
    for name, mutator in (
        ('no completion', lambda r: r.update(completion=None)),
        ('other state', lambda r: r['completion'].update(state='WAITING_PM')),
        ('result head', lambda r: r['completion']['evidence'].update(result_head=HEAD)),
        ('no result head key', lambda r: r['completion']['evidence'].pop('result_head')),
        ('no evidence', lambda r: r['completion'].update(evidence=None)),
        ('completion event', lambda r: r.update(completion_events=[{'event_id': 'e'}])),
        ('tombstone', lambda r: r.update(completion_event_tombstones=[{'event_id': 'e'}])),
        ('repair claim', lambda r: r.update(review_repair_claims=[{'pr': 1}])),
        ('merge attempt', lambda r: r.update(merge_attempt={'pr': 1})),
        ('abandonment', lambda r: r.update(abandonment={'reason': 'stop'})),
        ('published pr', lambda r: r.update(published_pr={'pr': 1})),
    ):
        with test_case.subTest(check=5, case=name):
            rec = record_builder()
            mutator(rec)
            test_case.assertEqual(
                classify_fn(rec, Probe()),
                start_failure.Verdict(False, 5),
            )
    rec_with_terminal = dict(record_builder(), completion_events=[TERMINAL_EVENT])
    test_case.assertEqual(
        classify_fn(rec_with_terminal, Probe()),
        start_failure.Verdict(True, None),
    )

    # Check 6: only an exact True from d6_unchanged passes.
    for name, probe in (
        ('false', Probe(False)),
        ('none', Probe(None)),
        ('truthy', Probe(1)),
        ('raising', Probe(error=LLMToolError('probe failed'))),
        ('raising os', Probe(error=OSError('gone'))),
    ):
        with test_case.subTest(check=6, probe=name):
            test_case.assertEqual(
                classify_fn(record_builder(), probe),
                start_failure.Verdict(False, 6),
            )
            test_case.assertEqual(probe.calls, [(SOURCE, ['src.py'])])
    test_case.assertEqual(checks_fn(record_builder()), start_failure.Verdict(True, None))


class AgyStartFailureTests(unittest.TestCase):
    def test_admitted_codes_pass_all_six_checks(self):
        self.assertEqual(
            start_failure.AGY_START_FAILURE_CODES,
            frozenset((
                'AGY_PROFILE_INVALID',
                'AGY_ENV_INVALID',
                'AGY_REQUEST_INVALID',
                'AGY_CONFIG_INVALID',
                'AGY_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT',
            )),
        )
        for code in sorted(start_failure.AGY_START_FAILURE_CODES):
            with self.subTest(code=code):
                rec = agy_record(error_code=code)
                probe = Probe()
                self.assertEqual(
                    start_failure.agy_record_checks(rec),
                    start_failure.Verdict(True, None),
                )
                self.assertEqual(
                    start_failure.agy_classify(rec, probe),
                    start_failure.Verdict(True, None),
                )
                self.assertEqual(probe.calls, [(SOURCE, ['src.py'])])

    def test_check_1_requires_agy_blocked_cli_developer(self):
        cases = {
            'not a dict': ['not', 'a', 'record'],
            'no developer': dict(agy_record(), developer=None),
            'claude profile': agy_record(provider_profile='claude'),
            'gw-agent profile': agy_record(provider_profile='gw-agent'),
            'wrong semantics': agy_record(backend_session_semantics='NO_NATIVE_SESSION_ID_EXPOSED'),
            'unavailable state': agy_record(state='DEVELOPER_UNAVAILABLE'),
            'responded state': agy_record(state='DEVELOPER_RESPONDED'),
            'pending state': agy_record(state='DEVELOPER_PENDING'),
        }
        for name, rec in cases.items():
            with self.subTest(case=name):
                probe = Probe()
                self.assertEqual(
                    start_failure.agy_classify(rec, probe),
                    start_failure.Verdict(False, 1),
                )
                self.assertEqual(probe.calls, [])

    def test_check_2_refuses_other_route_binding_and_post_spawn_codes(self):
        refused = (
            'CLAUDE_CONFIG_INVALID',
            'DEVELOPER_GW_AGENT_CONFIG_INVALID',
            'AGY_D6_BINDING_INVALID',
            'AGY_D6_BINDING_CHANGED',
            'AGY_DISPATCH_DENIED',
            'BLOCKED_WRITE_ISOLATION',
            'WORKFLOW_GRANT_REFUSED',
            'ROUTE_CONFIG_INVALID',
            'ROUTE_CONFIG_UNAVAILABLE',
            'AGY_TIMEOUT',
            'AGY_OUTPUT_INVALID',
            'AGY_OUTPUT_TOO_LARGE',
            'AGY_WRITE_SCOPE_VIOLATION',
            'AGY_QUOTA_EXHAUSTED',
            'AGY_GIT_STATE_CHANGED_SNAPSHOT',
            'AGY_BLOCKED',
            'AGY_EMPTY_RESULT',
            'AGY_RESULT_UNKNOWN',
            None,
            7,
        )
        for code in refused:
            with self.subTest(code=code):
                self.assertEqual(
                    start_failure.agy_classify(agy_record(error_code=code), Probe()),
                    start_failure.Verdict(False, 2),
                )

    def test_checks_3_to_6_fail_one_at_a_time(self):
        _check_3_to_6_suite(
            self,
            agy_record,
            start_failure.agy_record_checks,
            start_failure.agy_classify,
        )


class GwAgentStartFailureTests(unittest.TestCase):
    def test_admitted_codes_shape_and_pass_all_six_checks(self):
        self.assertGreater(len(start_failure.GW_AGENT_START_FAILURE_CODES), 0)
        for code in sorted(start_failure.GW_AGENT_START_FAILURE_CODES):
            with self.subTest(code=code):
                self.assertTrue(code.startswith('DEVELOPER_GW_AGENT_'))
                self.assertLessEqual(len(code), 64)
                rec = gw_agent_record(error_code=code)
                probe = Probe()
                self.assertEqual(
                    start_failure.gw_agent_record_checks(rec),
                    start_failure.Verdict(True, None),
                )
                self.assertEqual(
                    start_failure.gw_agent_classify(rec, probe),
                    start_failure.Verdict(True, None),
                )
                self.assertEqual(probe.calls, [(SOURCE, ['src.py'])])

    def test_check_1_requires_gw_agent_unavailable_cli_developer(self):
        cases = {
            'not a dict': ['not', 'a', 'record'],
            'no developer': dict(gw_agent_record(), developer=None),
            'claude profile': gw_agent_record(provider_profile='claude'),
            'agy profile': gw_agent_record(provider_profile='agy'),
            'wrong semantics': gw_agent_record(backend_session_semantics='NO_NATIVE_SESSION_ID_EXPOSED'),
            'blocked state': gw_agent_record(state='BLOCKED'),
            'responded state': gw_agent_record(state='DEVELOPER_RESPONDED'),
            'pending state': gw_agent_record(state='DEVELOPER_PENDING'),
        }
        for name, rec in cases.items():
            with self.subTest(case=name):
                probe = Probe()
                self.assertEqual(
                    start_failure.gw_agent_classify(rec, probe),
                    start_failure.Verdict(False, 1),
                )
                self.assertEqual(probe.calls, [])

    def test_check_2_refuses_other_route_binding_and_post_spawn_codes(self):
        refused = (
            'CLAUDE_CONFIG_INVALID',
            'AGY_CONFIG_INVALID',
            'GW_AGENT_CONFIG_INVALID',
            'DEVELOPER_GW_AGENT_D6_BINDING_INVALID',
            'DEVELOPER_GW_AGENT_D6_BINDING_CHANGED',
            'DEVELOPER_GW_AGENT_DISPATCH_DENIED',
            'DEVELOPER_DISPATCH_DENIED',
            'DEVELOPER_DISPATCH_FAILED',
            'DEVELOPER_BLOCKED_WRITE_ISOLATION',
            'DEVELOPER_WORKFLOW_GRANT_REFUSED',
            'DEVELOPER_GW_AGENT_SESSION_HOME_UNSAFE',
            'DEVELOPER_GW_AGENT_SESSION_LOCKED',
            'DEVELOPER_GW_AGENT_SESSION_BINDING_FAILED',
            'DEVELOPER_GW_AGENT_TIMEOUT',
            'DEVELOPER_GW_AGENT_OUTPUT_INVALID',
            'DEVELOPER_GW_AGENT_OUTPUT_TOO_LARGE',
            'DEVELOPER_GW_AGENT_WRITE_SCOPE_VIOLATION',
            'DEVELOPER_GW_AGENT_QUOTA_EXHAUSTED',
            'DEVELOPER_GW_AGENT_BUDGET_EXCEEDED',
            'DEVELOPER_GW_AGENT_BLOCKED',
            'DEVELOPER_GW_AGENT_GIT_STATE_CHANGED_SNAPSHOT',
            'DEVELOPER_RESULT_UNKNOWN',
            None,
            7,
        )
        for code in refused:
            with self.subTest(code=code):
                self.assertEqual(
                    start_failure.gw_agent_classify(gw_agent_record(error_code=code), Probe()),
                    start_failure.Verdict(False, 2),
                )

    def test_checks_3_to_6_fail_one_at_a_time(self):
        _check_3_to_6_suite(
            self,
            gw_agent_record,
            start_failure.gw_agent_record_checks,
            start_failure.gw_agent_classify,
        )


class ExistingFunctionsUnchangedTests(unittest.TestCase):
    """Existing record_checks, retry_checks and classify keep their results."""

    def test_claude_agy_and_gw_agent_records_unchanged(self):
        claude_rec = _record()
        self.assertEqual(start_failure.record_checks(claude_rec), start_failure.Verdict(True, None))
        self.assertEqual(start_failure.retry_checks(claude_rec), start_failure.Verdict(True, None))
        self.assertEqual(start_failure.classify(claude_rec, Probe()), start_failure.Verdict(True, None))

        for rec in (
            agy_record(),
            agy_record(error_code='AGY_QUOTA_EXHAUSTED'),
            gw_agent_record(),
            gw_agent_record(error_code='DEVELOPER_GW_AGENT_QUOTA_EXHAUSTED'),
        ):
            with self.subTest(profile=rec['developer']['provider_profile'],
                              code=rec['developer']['error_code']):
                probe = Probe()
                self.assertEqual(start_failure.record_checks(rec), start_failure.Verdict(False, 1))
                self.assertEqual(start_failure.retry_checks(rec), start_failure.Verdict(False, 1))
                self.assertEqual(start_failure.classify(rec, probe), start_failure.Verdict(False, 1))
                self.assertEqual(probe.calls, [])


if __name__ == '__main__':
    unittest.main()
