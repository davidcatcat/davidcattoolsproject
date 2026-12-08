"""#3840: a Claude Developer run refused at login gets its own auth refusal code.

A failed Claude CLI result whose structured api_error_status is 401 or 403 is
CLAUDE_AUTH_FAILED (not CLAUDE_STATUS_FAILED). The worker's quota layer then
holds a FAIL that refuses new dispatches until a recovery is recorded through
record_owner_recovery, and task retry-start admits the run as account-side, so
it does not spend a start retry. Any other status, no status and quota stops
are unchanged. No provider reply text or stderr is kept for the new code.

Test data (Owner #763 A): plain English prose, fixed hex ids and digests only;
no credential-shaped value. Every store lives in a temporary directory or in
memory.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from llmtool import start_failure  # noqa: E402
from llmtool import task_completion  # noqa: E402
from llmtool import task_store  # noqa: E402
from llmtool import task_submission_cli as cli  # noqa: E402
from llmtool import worker_availability as wa  # noqa: E402
from llmtool import worker_availability_quota as waq  # noqa: E402
from llmtool import worker_dispatch  # noqa: E402
from llmtool.developer_routes import ClaudeRoute, RouteError  # noqa: E402
from llmtool.developer_routes import claude as claude_route  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402
import test_developer_route_claude as route_tests  # noqa: E402
import test_start_failure as pure  # noqa: E402
import test_status_failed_retry_start_3232 as status_pure  # noqa: E402
import test_task_retry_start as wired  # noqa: E402
import worker_policy_fixture  # noqa: E402

AUTH = 'CLAUDE_AUTH_FAILED'
WORKER = 'claude-developer'
TASK = '1' * 32
REPLY = 'Fixture provider reply: the account login has lapsed, please sign in again.'
STDERR = b'Fixture stderr line: the account login has lapsed.'
REPO = {'slug': 'davidcatcat/davidcattoolsproject', 'dispatch_issue': 289,
        'dispatch_evidence_pr': 1}
ALLOWED = SimpleNamespace(allowed=True, reason_code='OWNER_POLICY_ALLOWED')
MARKER = '<!-- activity: type=pm_progress actor=PM target=Owner status=ANSWERED -->'


def _session():
    return '00000000-0000-4000-8000-000000000001'


def _envelope(**updates):
    value = {'type': 'result', 'subtype': 'success', 'is_error': True,
             'session_id': _session(), 'result': REPLY, 'num_turns': 1,
             'duration_ms': 3323}
    value.update(updates)
    return json.dumps(value).encode()


def _parsed(route, **updates):
    return route.parse_output(_envelope(**updates), b'', '')


class AuthStatusRouteTests(unittest.TestCase):
    """Acceptance 1, 4, 5: the route decides from api_error_status only."""

    def setUp(self):
        self.route = ClaudeRoute({'executable': 'claude'})

    def status_error(self, parsed):
        with self.assertRaises(RouteError) as caught:
            self.route.validate_status(parsed)
        return caught.exception

    def test_401_and_403_are_the_auth_code_and_the_reply_is_withheld(self):
        for status in (401, 403):
            with self.subTest(status=status):
                parsed = _parsed(self.route, api_error_status=status)
                self.assertTrue(self.route.provider_auth_reported(parsed))
                self.assertFalse(self.route.quota_exhausted(parsed, b''))
                error = self.status_error(parsed)
                self.assertEqual(error.code, AUTH)
                self.assertEqual(error.code, claude_route.AUTH_FAILURE_CODE)
                self.assertEqual(error.code, start_failure.AUTH_FAILURE_CODE)
                self.assertEqual(error.stderr_excerpt, '')
                self.assertEqual(parsed['summary'], '')
                self.assertNotIn('result', parsed['raw'])
                self.assertNotIn(REPLY, json.dumps(parsed))
                self.assertNotIn(REPLY, str(error))
                # Structured run evidence stays.
                self.assertEqual(self.route.cli_fields,
                                 {'subtype': 'SUCCESS', 'is_error': True,
                                  'num_turns': 1, 'duration_ms': 3323})

    def test_other_or_no_status_stays_status_failed_with_the_reply(self):
        cases = {'400': 400, '404': 404, '500': 500, 'text 401': '401',
                 'bool': True, 'float 401': 401.0}
        for name, status in cases.items():
            with self.subTest(case=name):
                parsed = _parsed(self.route, api_error_status=status)
                self.assertFalse(self.route.provider_auth_reported(parsed))
                error = self.status_error(parsed)
                self.assertEqual(error.code, 'CLAUDE_STATUS_FAILED')
                self.assertIsNone(error.stderr_excerpt)
                self.assertEqual(parsed['raw']['result'], REPLY)
        parsed = _parsed(self.route)
        self.assertEqual(self.status_error(parsed).code, 'CLAUDE_STATUS_FAILED')
        self.assertEqual(parsed['raw']['result'], REPLY)

    def test_reply_text_never_decides(self):
        parsed = _parsed(self.route, result='HTTP 401 unauthorized, login expired')
        self.assertFalse(self.route.provider_auth_reported(parsed))
        self.assertEqual(self.status_error(parsed).code, 'CLAUDE_STATUS_FAILED')

    def test_a_successful_or_sessionless_result_is_never_auth(self):
        parsed = _parsed(self.route, api_error_status=401, is_error=False)
        self.assertFalse(self.route.provider_auth_reported(parsed))
        parsed = _parsed(self.route, api_error_status=401)
        parsed['session_id'] = None
        self.assertFalse(self.route.provider_auth_reported(parsed))
        self.assertFalse(self.route.provider_auth_reported(claude_route._quota_fallback()))

    def test_quota_stops_are_unchanged(self):
        parsed = _parsed(self.route, api_error_status=429)
        self.assertTrue(self.route.quota_exhausted(parsed, b''))
        self.assertTrue(self.route.provider_quota_reported(parsed))
        self.assertFalse(self.route.provider_auth_reported(parsed))
        error = self.status_error(claude_route._quota_fallback())
        self.assertEqual(error.code, 'CLAUDE_QUOTA_EXHAUSTED')


class AuthRunRouteTests(route_tests.ClaudeRouteTests):
    """The real run_route on a fake CLI result, and the delegate's record of it."""

    def test_run_route_records_the_auth_code_without_stderr(self):
        for status in (401, 403):
            with self.subTest(status=status):
                with self.assertRaises(RouteError) as caught:
                    self.run_case(code=1, stderr=STDERR, stdout=self.envelope(
                        is_error=True, api_error_status=status, result=REPLY))
                self.assertEqual(caught.exception.code, AUTH)
                self.assertEqual(caught.exception.stderr_excerpt, '')

    def test_run_route_quota_and_other_statuses_are_unchanged(self):
        cases = (
            (self.envelope(is_error=True, api_error_status=429), 'CLAUDE_QUOTA_EXHAUSTED'),
            # A quota reply comes first, as before, even with a 401 status.
            (self.envelope(is_error=True, api_error_status=401, result='rate limit reached'),
             'CLAUDE_QUOTA_EXHAUSTED'),
            (self.envelope(is_error=True, api_error_status=500, result=REPLY),
             'CLAUDE_STATUS_FAILED'),
            (self.envelope(is_error=True, result=REPLY), 'CLAUDE_STATUS_FAILED'),
        )
        for stdout, expected in cases:
            with self.subTest(expected=expected):
                with self.assertRaises(RouteError) as caught:
                    self.run_case(code=1, stdout=stdout)
                self.assertEqual(caught.exception.code, expected)

    def test_delegate_record_keeps_no_reply_or_stderr_text(self):
        self.route = cli._DiagnosedClaudeRoute({'executable': 'claude'})
        with self.assertRaises(RouteError) as caught:
            self.run_case(code=1, stderr=STDERR, stdout=self.envelope(
                is_error=True, api_error_status=401, result=REPLY))
        exc = caught.exception
        developer = {'assignment_id': '2' * 32, 'provider_profile': 'claude',
                     'state': 'DEVELOPER_DISPATCHING'}
        # The delegate's RouteError branch, in its order.
        cli._claude_route_refusal_record(developer, exc, exc.code, model='claude-opus-5-5',
                                         result=None, owner_gate_denied=False)
        parsed_cli_result = self.route.parsed_cli_result
        self.assertIsInstance(parsed_cli_result, dict)
        cli._attach_developer_reply(developer, parsed_cli_result.get('result'))
        writes = []
        store = SimpleNamespace(update=lambda task_id, **changes: writes.append(
            (task_id, json.loads(json.dumps(changes, default=str)))))
        cli._persist_claude_route_refusal(store, TASK, developer, exc, exc.code,
                                          route=self.route, result=None,
                                          owner_gate_denied=False)
        self.assertEqual(developer['state'], 'BLOCKED')
        self.assertEqual(developer['error_code'], AUTH)
        self.assertNotIn('reported', developer)
        self.assertEqual(len(writes), 1)
        stored = json.dumps(writes[0], default=str)
        self.assertNotIn(REPLY, stored)
        self.assertNotIn(STDERR.decode(), stored)
        # Not bare 'lapsed': the structured execution field elapsed_ms contains it.
        self.assertNotIn('login has lapsed', stored)


class _StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve() / 'tasks'
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        self.store = task_store.TaskStore(self.root)
        self.policy_path = worker_policy_fixture.install(self)
        for patcher in (mock.patch.object(worker_dispatch, 'repository_config',
                                          return_value=REPO),
                        mock.patch.object(task_completion, '_trusted_slug',
                                          return_value=REPO['slug'])):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=10)

    def record(self, code):
        execution = {'status': 'BLOCKED', 'native_session_id': None, 'process_exit_code': 1,
                     'stdout_sha256': 'e' * 64, 'elapsed_ms': 3700,
                     'cleanup_status': 'CONFIRMED', 'usage_source': 'UNKNOWN',
                     'source_bytes': None, 'source_file_count': None,
                     'source_manifest_sha256': None}
        return {'task_id': TASK, 'state': 'PM_RESPONDED', 'developer': {
            'assignment_id': '2' * 32, 'provider_profile': 'claude', 'state': 'BLOCKED',
            'error_code': code, 'usage': None, 'artifact': None, 'execution': execution}}

    def quota(self):
        return self.store.get_worker_observations()[WORKER][wa.QUOTA_LAYER]

    def gate(self):
        with mock.patch.object(worker_dispatch, 'evaluate', return_value=ALLOWED):
            code, _basis = cli._quota_gate(self.store, 'claude', owner_assignment_ref=None,
                                           policy_task_id='d6-task')
        return code

    def delegate_checked(self):
        args = SimpleNamespace(task_id=TASK, provider='claude', pm_session=None,
                               owner_ref=None, executor_task='d6-task')
        with mock.patch('llmtool.pm_caller.check_caller', return_value=None), \
                mock.patch('llmtool.load_hold.refusal', return_value=None), \
                mock.patch.object(cli, '_auto_direct_replacement',
                                  side_effect=lambda a, s: a), \
                mock.patch.object(cli, '_delegate_with_scope_advice',
                                  side_effect=lambda a, s, call: call()), \
                mock.patch.object(worker_dispatch, 'evaluate', return_value=ALLOWED), \
                mock.patch.object(cli, 'run_task_delegate', return_value=0) as delegate:
            try:
                return cli.run_task_delegate_checked(args, store=self.store), delegate
            except LLMToolError as error:
                return error, delegate


class AuthObservationTests(_StoreCase):
    """Acceptance 2, 4, 5: the observation, the gate and the recovery."""

    def test_auth_record_writes_a_held_fail_with_no_text(self):
        record = self.record(AUTH)
        self.assertIsNone(wa.classify(record))
        self.assertTrue(waq.auth_failed(record))
        self.assertEqual(wa.observe(self.store, record, now=self.now), waq.AUTH_FAILED)
        entry = self.quota()
        self.assertEqual((entry['status'], entry['source']), ('FAIL', 'LOCAL_OBSERVATION'))
        self.assertEqual(entry['observed_at'], wa._stamp(self.now))
        self.assertEqual(entry['fresh_until'], wa._stamp(self.now + waq.AUTH_HOLD_FOR))
        self.assertGreater(waq.AUTH_HOLD_FOR, wa.FRESH_FOR)
        self.assertLessEqual(waq.AUTH_HOLD_FOR, wa.MAX_RESET_WINDOW)
        self.assertTrue(wa.fresh_quota_fail(self.store, WORKER))
        # A provider reset never shortens the auth hold.
        wa.observe(self.store, record, now=self.now,
                   reset_at=wa._stamp(self.now + timedelta(minutes=20)))
        self.assertEqual(self.quota()['fresh_until'],
                         wa._stamp(self.now + waq.AUTH_HOLD_FOR))
        stored = json.dumps(self.store.get_worker_observations(), default=str)
        self.assertNotIn(REPLY, stored)
        self.assertNotIn('login has lapsed', stored)

    def test_dispatch_is_refused_before_launch_until_recovery(self):
        self.assertIsNone(self.gate())
        wa.observe(self.store, self.record(AUTH), now=self.now)
        self.assertEqual(self.gate(), wa.REFUSAL_CODE)
        result, delegate = self.delegate_checked()
        self.assertIsInstance(result, LLMToolError)
        self.assertTrue(str(result).startswith(wa.REFUSAL_CODE))
        delegate.assert_not_called()
        # Still refused later inside the hold (no 30-minute expiry).
        self.assertEqual(self.gate(), wa.REFUSAL_CODE)

        created = wa._stamp(self.now + timedelta(minutes=5))
        url = f"https://github.com/{REPO['slug']}/issues/3840#issuecomment-7000001"
        comment = {'html_url': url,
                   'issue_url': f"https://api.github.com/repos/{REPO['slug']}/issues/3840",
                   'created_at': created, 'updated_at': created,
                   'body': MARKER + '\nThe login was renewed for ' + WORKER + '.'}
        recovered = wa.record_owner_recovery(self.store, WORKER, url,
                                             github_get=lambda path: dict(comment))
        self.assertEqual(recovered['after']['status'], 'PASS')
        self.assertFalse(wa.fresh_quota_fail(self.store, WORKER))
        self.assertIsNone(self.gate())
        result, delegate = self.delegate_checked()
        self.assertEqual(result, 0)
        delegate.assert_called_once()

    def test_status_failure_and_quota_stop_are_observed_as_before(self):
        status = self.record('CLAUDE_STATUS_FAILED')
        self.assertFalse(waq.auth_failed(status))
        self.assertIsNone(wa.observe(self.store, status, now=self.now))
        self.assertEqual(self.quota()['status'], 'UNKNOWN')
        self.assertIsNone(self.gate())
        quota = self.record('CLAUDE_QUOTA_EXHAUSTED')
        self.assertFalse(waq.auth_failed(quota))
        self.assertEqual(wa.observe(self.store, quota, now=self.now), wa.QUOTA_EXHAUSTED)
        self.assertEqual(self.quota()['fresh_until'], wa._stamp(self.now + wa.FRESH_FOR))
        self.assertEqual(self.gate(), wa.REFUSAL_CODE)

    def available(self):
        record = self.record(None)
        record['developer']['state'] = 'DEVELOPER_RESPONDED'
        record['developer']['execution'].update(
            provider_evidence={'basis': 'CLI_USAGE', 'accepted': True},
            usage_source='CLI_REPORTED')
        record['developer']['usage'] = {'total_tokens': 10}
        return record

    def recover(self, minutes):
        created = wa._stamp(self.now + timedelta(minutes=minutes))
        url = f"https://github.com/{REPO['slug']}/issues/3840#issuecomment-7000002"
        comment = {'html_url': url,
                   'issue_url': f"https://api.github.com/repos/{REPO['slug']}/issues/3840",
                   'created_at': created, 'updated_at': created,
                   'body': MARKER + '\nThe login was renewed for ' + WORKER + '.'}
        return wa.record_owner_recovery(self.store, WORKER, url,
                                        now=self.now + timedelta(minutes=minutes),
                                        github_get=lambda path: dict(comment))

    def test_later_ordinary_results_keep_the_auth_hold_until_recovery(self):
        # Review F2: runs already in flight finish after the auth refusal.
        self.assertEqual(wa.classify(self.available()), wa.AVAILABLE)
        wa.observe(self.store, self.record(AUTH), now=self.now)
        held = self.quota()
        self.assertTrue(waq.is_auth_hold(held, WORKER))
        later = (self.available(), self.record('CLAUDE_QUOTA_EXHAUSTED'),
                 self.record('CLAUDE_STATUS_FAILED'))
        for offset, record in enumerate(later, start=1):
            with self.subTest(code=record['developer']['error_code']):
                # The returned classification is unchanged; only the write is held.
                self.assertEqual(wa.observe(self.store, record,
                                            now=self.now + timedelta(minutes=offset)),
                                 wa.classify(record))
                self.assertEqual(self.quota(), held)
                self.assertEqual(self.gate(), wa.REFUSAL_CODE)
        result, delegate = self.delegate_checked()
        self.assertIsInstance(result, LLMToolError)
        delegate.assert_not_called()
        # A newer auth refusal replaces the hold with a newer one.
        wa.observe(self.store, self.record(AUTH), now=self.now + timedelta(minutes=4))
        self.assertEqual(self.quota()['observed_at'],
                         wa._stamp(self.now + timedelta(minutes=4)))
        self.assertTrue(waq.is_auth_hold(self.quota(), WORKER))
        # Only the recovery command clears it; ordinary results then write again.
        self.assertEqual(self.recover(5)['after']['status'], 'PASS')
        self.assertFalse(waq.is_auth_hold(self.quota(), WORKER))
        self.assertIsNone(self.gate())
        wa.observe(self.store, self.record('CLAUDE_QUOTA_EXHAUSTED'),
                   now=self.now + timedelta(minutes=6))
        self.assertEqual(self.quota()['fresh_until'],
                         wa._stamp(self.now + timedelta(minutes=6) + wa.FRESH_FOR))
        self.assertFalse(waq.is_auth_hold(self.quota(), WORKER))

    def test_a_quota_fail_is_never_read_as_an_auth_hold(self):
        # Same hold length as an auth hold, but not the auth hold digest.
        wa.observe(self.store, self.record('CLAUDE_QUOTA_EXHAUSTED'), now=self.now,
                   reset_at=self.now + waq.AUTH_HOLD_FOR)
        entry = self.quota()
        self.assertEqual(entry['fresh_until'], wa._stamp(self.now + waq.AUTH_HOLD_FOR))
        self.assertFalse(waq.is_auth_hold(entry, WORKER))
        wa.observe(self.store, self.available(), now=self.now + timedelta(minutes=1))
        self.assertEqual(self.quota()['status'], 'PASS')
        for entry in (None, {}, {'status': 'PASS'}):
            self.assertFalse(waq.is_auth_hold(entry, WORKER))

    def test_unreadable_store_never_blocks_an_ordinary_write(self):
        writes = []
        store = SimpleNamespace(
            get_worker_observations=mock.Mock(side_effect=LLMToolError('unreadable')),
            record_worker_observation=lambda **kwargs: writes.append(kwargs))
        self.assertEqual(wa.observe(store, self.available(), now=self.now), wa.AVAILABLE)
        self.assertEqual([w['status'] for w in writes], ['PASS'])

    def test_lookalike_codes_and_other_routes_are_not_auth(self):
        for code in ('CLAUDE_AUTH_FAILED_RETRY', 'AUTH_FAILED', 'AGY_AUTH_FAILED', None):
            with self.subTest(code=code):
                self.assertFalse(waq.auth_failed(self.record(code)))
        other = self.record(AUTH)
        other['developer']['provider_profile'] = 'agy'
        self.assertFalse(waq.auth_failed(other))
        for record in (None, {}, {'developer': None}):
            self.assertFalse(waq.auth_failed(record))


def auth_record(**developer_overrides):
    overrides = {'error_code': AUTH}
    overrides.update(developer_overrides)
    return status_pure.status_failed_record(**overrides)


class AuthRetryChecksTests(unittest.TestCase):
    """Acceptance 3 and 4: retry-start admits it as account-side."""

    def test_auth_failure_is_account_side_and_admitted_by_retry_checks(self):
        record = auth_record()
        self.assertIn(AUTH, start_failure.NEVER_START_FAILURE_CODES)
        self.assertNotIn(AUTH, start_failure.START_FAILURE_CODES)
        self.assertEqual(start_failure.record_checks(record), start_failure.Verdict(False, 2))
        self.assertEqual(start_failure.retry_checks(record), start_failure.Verdict(True, None))
        self.assertEqual(start_failure.classify(record, pure.Probe()),
                         start_failure.Verdict(True, None))
        self.assertTrue(start_failure.is_account_side_failure(record['developer']))

    def test_auth_failure_needs_the_same_empty_run_evidence(self):
        cases = (({'claude_failure_evidence': dict(status_pure.EVIDENCE, num_turns=2)}, 2),
                 ({'claude_failure_evidence': None}, 2),
                 ({'usage': {'total_tokens': 10}}, 3),
                 ({'execution': dict(status_pure.EXECUTION, cleanup_status='UNKNOWN')}, 4))
        for change, check in cases:
            with self.subTest(change=sorted(change)):
                record = auth_record(**change)
                self.assertEqual(start_failure.classify(record, pure.Probe()),
                                 start_failure.Verdict(False, check))
                self.assertFalse(start_failure.is_account_side_failure(record['developer']))

    def test_archived_auth_failure_does_not_count(self):
        failed = dict(auth_record()['developer'], assignment_id='3' * 32)
        entry = {'failed_developer': failed, 'record_sha256': 'd' * 64,
                 'retry_assignment_id': '4' * 32, 'd6_head': 'a' * 40,
                 'retried_at': '2026-12-08T00:00:00Z', 'pm_session_id': 'pm-start-retry'}
        self.assertEqual(start_failure.count_true_start_retries(
            {'start_failures': [entry], 'dispatch_audit': []}, limit=2), 0)
        true_failed = dict(failed, error_code='CLAUDE_STATUS_FAILED',
                           claude_failure_evidence=dict(status_pure.EVIDENCE, num_turns=3))
        self.assertEqual(start_failure.count_true_start_retries(
            {'start_failures': [dict(entry, failed_developer=true_failed)],
             'dispatch_audit': []}, limit=2), 1)


class AuthRetryStartTests(wired.TaskRetryStartTests):
    """The real retry-start command on a Task whose run ended CLAUDE_AUTH_FAILED."""

    def auth_failed(self, record, **extra):
        failed = dict(record['developer'], error_code=AUTH,
                      claude_failure_evidence=dict(status_pure.EVIDENCE),
                      execution={
                          'status': 'BLOCKED', 'native_session_id': None,
                          'process_exit_code': 1,
                          'stdout_sha256': wired._sha256('auth failure output'),
                          'elapsed_ms': 3700, 'cleanup_status': 'CONFIRMED',
                          'usage_source': 'UNKNOWN', 'source_bytes': None,
                          'source_file_count': None, 'source_manifest_sha256': None})
        failed.update(extra)
        self.store.force(record['task_id'], developer=failed)
        return self.store.get(record['task_id'])

    def test_auth_failures_do_not_use_up_retry_starts(self):
        record = self.started_task()
        for _ in range(2):
            record = self.auth_failed(self.store.get(record['task_id']))
            status, _route = self.retry(record['task_id'],
                                        route=wired.Route(error='CLAUDE_CONFIG_INVALID'))
            self.assertEqual(status, 1)
        current = self.store.get(record['task_id'])
        self.assertEqual(len(current['start_failures']), 2)
        self.assertEqual(cli._start_retry_count(current), 0)
        record = self.auth_failed(current)
        status, _route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        self.assertEqual(self.store.get(record['task_id'])['developer']['state'],
                         'DEVELOPER_RESPONDED')

    def test_auth_failure_after_two_turns_refuses_check_2(self):
        record = self.auth_failed(self.started_task(),
                                  claude_failure_evidence=dict(status_pure.EVIDENCE,
                                                               num_turns=2))
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 2', str(error))


def load_tests(loader, tests, pattern):
    # Run only this module's own tests, not the inherited ones.
    suite = unittest.TestSuite()
    for case in (AuthStatusRouteTests, AuthObservationTests, AuthRetryChecksTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    for case in (AuthRunRouteTests, AuthRetryStartTests):
        for name in loader.getTestCaseNames(case):
            if name in case.__dict__:
                suite.addTest(case(name))
    return suite


if __name__ == '__main__':
    unittest.main()
