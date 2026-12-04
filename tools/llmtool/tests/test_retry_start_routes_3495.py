"""#3495: start_failure admits AGY and OpenCode git-state pre-spawn snapshot codes.

Covers acceptance for Issue #3495:
- AGY admits only AGY_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT.
- OpenCode admits only OPENCODE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT.
- gw-agent is not admitted.
- Checks 2 to 6 remain unchanged and apply to the newly admitted routes.
- Claude quota and status-failure admissions remain Claude-only.

All text is plain prose (Owner #763 A).
"""

import unittest

from llmtool import start_failure

import test_start_failure as start_failure_fixture

SOURCE = start_failure_fixture.SOURCE
HEAD = start_failure_fixture.HEAD

ADMITTED_ROUTE_CODES = (
    ('agy', 'AGY_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT', (
        'AGY_CONFIG_INVALID',
        'AGY_REQUEST_INVALID',
        'AGY_BLOCKED',
        'AGY_EMPTY_RESULT',
        'AGY_QUOTA_EXHAUSTED',
        'AGY_DISPATCH_DENIED',
        'AGY_GIT_STATE_CHANGED_SNAPSHOT',
        'CLAUDE_CONFIG_INVALID',
        'CLAUDE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT',
        'OPENCODE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT',
    )),
    ('opencode', 'OPENCODE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT', (
        'OPENCODE_PROVIDER_FAILED',
        'OPENCODE_RATE_LIMITED',
        'OPENCODE_FREE_LIMIT',
        'OPENCODE_OUTPUT_TRUNCATED',
        'OPENCODE_D6_BINDING_CHANGED',
        'OPENCODE_GIT_STATE_CHANGED_SNAPSHOT',
        'CLAUDE_CONFIG_INVALID',
        'CLAUDE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT',
        'AGY_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT',
    )),
)


class RouteStartFailureTests(unittest.TestCase):
    def assertVerdict(self, verdict, check):
        if check is None:
            self.assertEqual(verdict, start_failure.Verdict(True, None))
        else:
            self.assertEqual(verdict, start_failure.Verdict(False, check))

    def test_admitted_codes_pass_all_checks_for_each_new_route(self):
        clean_execution = {
            'status': 'BLOCKED',
            'native_session_id': None,
            'process_exit_code': None,
            'stdout_sha256': None,
            'elapsed_ms': 5,
            'cleanup_status': 'CONFIRMED',
        }
        for route_name, admitted_code, _other_codes in ADMITTED_ROUTE_CODES:
            for execution in (None, clean_execution):
                with self.subTest(route=route_name, execution=execution):
                    record = start_failure_fixture.start_failure_record(
                        provider_profile=route_name,
                        error_code=admitted_code,
                        execution=execution,
                    )
                    probe = start_failure_fixture.Probe()
                    self.assertVerdict(start_failure.record_checks(record), None)
                    self.assertVerdict(start_failure.retry_checks(record), None)
                    self.assertVerdict(start_failure.classify(record, probe), None)
                    self.assertEqual(probe.calls, [(SOURCE, ['src.py'])])

    def test_other_codes_of_same_or_other_route_are_refused_check_2(self):
        for route_name, _admitted_code, other_codes in ADMITTED_ROUTE_CODES:
            for code in other_codes:
                with self.subTest(route=route_name, code=code):
                    record = start_failure_fixture.start_failure_record(
                        provider_profile=route_name,
                        error_code=code,
                    )
                    probe = start_failure_fixture.Probe()
                    self.assertVerdict(start_failure.record_checks(record), 2)
                    self.assertVerdict(start_failure.retry_checks(record), 2)
                    self.assertVerdict(start_failure.classify(record, probe), 2)
                    self.assertEqual(probe.calls, [])

    def test_result_or_process_facts_are_refused_per_new_route(self):
        clean_execution = {
            'status': 'BLOCKED',
            'native_session_id': None,
            'process_exit_code': None,
            'stdout_sha256': None,
            'elapsed_ms': 5,
            'cleanup_status': 'CONFIRMED',
        }
        result_cases = {
            'artifact': {'artifact': 'diff --git a/src.py b/src.py\n'},
            'artifact_sha256': {'artifact_sha256': 'b' * 64},
            'usage': {'usage': {'total_tokens': 10}},
            'progress': {'progress': {'state': 'QUOTA_EXHAUSTED'}},
            'changed_files': {'changed_files': ['src.py']},
            'blocked_reason': {'blocked_reason': 'OWNER_DISPATCH_DENIED'},
        }
        process_cases = {
            'native_session_id': {'execution': dict(clean_execution, native_session_id='session-1')},
            'process_exit_code': {'execution': dict(clean_execution, process_exit_code=1)},
            'stdout_sha256': {'execution': dict(clean_execution, stdout_sha256='d' * 64)},
            'cleanup_unknown': {'execution': dict(clean_execution, cleanup_status='UNKNOWN')},
        }
        for route_name, admitted_code, _other_codes in ADMITTED_ROUTE_CODES:
            for name, changes in result_cases.items():
                with self.subTest(route=route_name, check=3, case=name):
                    record = start_failure_fixture.start_failure_record(
                        provider_profile=route_name,
                        error_code=admitted_code,
                        **changes,
                    )
                    self.assertVerdict(start_failure.classify(record, start_failure_fixture.Probe()), 3)
            for name, changes in process_cases.items():
                with self.subTest(route=route_name, check=4, case=name):
                    record = start_failure_fixture.start_failure_record(
                        provider_profile=route_name,
                        error_code=admitted_code,
                        **changes,
                    )
                    self.assertVerdict(start_failure.classify(record, start_failure_fixture.Probe()), 4)

    def test_checks_5_and_6_still_apply_to_new_routes(self):
        for route_name, admitted_code, _other_codes in ADMITTED_ROUTE_CODES:
            with self.subTest(route=route_name, check=5):
                record = start_failure_fixture.start_failure_record(
                    provider_profile=route_name,
                    error_code=admitted_code,
                )
                record['completion']['evidence']['result_head'] = HEAD
                self.assertVerdict(start_failure.classify(record, start_failure_fixture.Probe()), 5)
            with self.subTest(route=route_name, check=6):
                record = start_failure_fixture.start_failure_record(
                    provider_profile=route_name,
                    error_code=admitted_code,
                )
                self.assertVerdict(
                    start_failure.classify(record, start_failure_fixture.Probe(result=False)),
                    6,
                )

    def test_gw_agent_and_non_cli_session_semantics_are_refused_check_1(self):
        for code in (
            'DEVELOPER_GW_AGENT_CONFIG_INVALID',
            'AGY_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT',
            'OPENCODE_GIT_STATE_CHANGED_PRE_SPAWN_SNAPSHOT',
            'CLAUDE_CONFIG_INVALID',
        ):
            with self.subTest(profile='gw-agent', code=code):
                record = start_failure_fixture.start_failure_record(
                    provider_profile='gw-agent',
                    error_code=code,
                )
                self.assertVerdict(start_failure.record_checks(record), 1)
                self.assertVerdict(start_failure.retry_checks(record), 1)
                self.assertVerdict(start_failure.classify(record, start_failure_fixture.Probe()), 1)

        for route_name, admitted_code, _other_codes in ADMITTED_ROUTE_CODES:
            with self.subTest(profile=route_name, semantics='NO_NATIVE_SESSION_ID_EXPOSED'):
                record = start_failure_fixture.start_failure_record(
                    provider_profile=route_name,
                    backend_session_semantics='NO_NATIVE_SESSION_ID_EXPOSED',
                    error_code=admitted_code,
                )
                self.assertVerdict(start_failure.classify(record, start_failure_fixture.Probe()), 1)

    def test_claude_quota_and_status_failure_admissions_stay_claude_only(self):
        for route_name, _admitted_code, _other_codes in ADMITTED_ROUTE_CODES:
            with self.subTest(route=route_name, kind='quota'):
                record = start_failure_fixture.quota_stop_record(
                    provider_profile=route_name,
                    error_code='CLAUDE_QUOTA_EXHAUSTED',
                )
                self.assertVerdict(start_failure.retry_checks(record), 2)
                self.assertVerdict(start_failure.classify(record, start_failure_fixture.Probe()), 2)
            with self.subTest(route=route_name, kind='status'):
                record = start_failure_fixture.start_failure_record(
                    provider_profile=route_name,
                    error_code='CLAUDE_STATUS_FAILED',
                    claude_failure_evidence={'subtype': 'SUCCESS', 'is_error': True, 'num_turns': 1},
                    execution={
                        'status': 'BLOCKED',
                        'native_session_id': None,
                        'process_exit_code': 1,
                        'stdout_sha256': 'b' * 64,
                        'cleanup_status': 'CONFIRMED',
                    },
                )
                self.assertVerdict(start_failure.retry_checks(record), 2)
                self.assertVerdict(start_failure.classify(record, start_failure_fixture.Probe()), 2)


if __name__ == '__main__':
    unittest.main()
