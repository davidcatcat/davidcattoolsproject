"""#3840: a Claude Developer start the CLI refused for authentication.

A Claude CLI result reporting API error status 401 or 403 is recorded as
CLAUDE_AUTH_REFUSED (not CLAUDE_STATUS_FAILED). It holds claude-developer out
of dispatch until a recovery is recorded with the worker recovery command
(record_owner_recovery), and a retry of it never uses up a start retry.

What runs for real: the Claude route parser and run_route (in a temporary Git
D6), run_task_claude_delegate, a TaskStore in a temporary directory, the
worker observation, gate and recovery code, the start-failure predicate and
task retry-start. What is injected: the fake CLI process output, the GitHub
comment read of the recovery, the D6 registry reads and the Owner policy file
(worker_policy_fixture), exactly as the existing harnesses do.

Test data rule (Owner #763 A): plain prose markers and digests of fixed prose
only; no credential-shaped string. No screen function is touched.
"""

from __future__ import annotations

import contextlib
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from llmtool import start_failure  # noqa: E402
from llmtool import task_completion  # noqa: E402
from llmtool import task_store  # noqa: E402
from llmtool import task_submission_cli as cli  # noqa: E402
from llmtool import worker_availability as wa  # noqa: E402
from llmtool import worker_availability_quota as quota  # noqa: E402
from llmtool import worker_dispatch  # noqa: E402
from llmtool.developer_routes import ClaudeRoute, RouteError  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402

import review_trust_fixture  # noqa: E402
import test_claude_failure_evidence as evidence_harness  # noqa: E402
import test_start_failure as pure  # noqa: E402
import test_task_retry_start as wired  # noqa: E402
import worker_policy_fixture  # noqa: E402

AUTH = 'CLAUDE_AUTH_REFUSED'
WORKER = 'claude-developer'
SESSION = '12345678-1234-4234-8234-123456789abc'
PROSE = 'AUTH-PROSE-MARKER-3840'
TASK = '1' * 32
OTHER_TASK = '4' * 32
REPO = {'slug': 'davidcatcat/davidcattoolsproject', 'dispatch_issue': 289,
        'dispatch_evidence_pr': 1}
RELAY_URL = ('https://github.com/davidcatcat/davidcattoolsproject/issues/3840'
             '#issuecomment-7000000001')
MARKER = '<!-- activity: type=pm_progress actor=PM target=Owner status=ANSWERED -->'
CLI_USAGE = {'basis': 'CLI_USAGE', 'accepted': True}
TOKENS = {'prompt_tokens': 120, 'completion_tokens': 30, 'total_tokens': 150}
EVIDENCE = {'subtype': 'SUCCESS', 'is_error': True, 'num_turns': 1,
            'duration_ms': 3323, 'process_exit_code': 1}
EXECUTION = {'status': 'BLOCKED', 'native_session_id': None, 'process_exit_code': 1,
             'stdout_sha256': 'b' * 64, 'cleanup_status': 'CONFIRMED'}


def setUpModule():
    # The real-delegate harness (test_claude_failure_evidence) uses these.
    review_trust_fixture.start_module()
    worker_policy_fixture.start_module()


def tearDownModule():
    worker_policy_fixture.stop_module()
    review_trust_fixture.stop_module()


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _stamp(value):
    return value.strftime('%Y-%m-%dT%H:%M:%SZ')


def _comment(created_at, worker=WORKER):
    return {'id': 7000000001, 'html_url': RELAY_URL,
            'issue_url': f"https://api.github.com/repos/{REPO['slug']}/issues/3840",
            'created_at': created_at, 'updated_at': created_at,
            'body': MARKER + '\n' + worker + ' login renewed'}


def _developer(code=None, *, evidence=None, usage=None, usage_source='UNKNOWN',
               created_at=None):
    execution = {'status': 'BLOCKED', 'native_session_id': None, 'process_exit_code': 1,
                 'stdout_sha256': 'e' * 64, 'elapsed_ms': 1500,
                 'cleanup_status': 'CONFIRMED', 'usage_source': usage_source,
                 'source_bytes': None, 'source_file_count': None,
                 'source_manifest_sha256': None}
    if evidence is not None:
        execution['provider_evidence'] = dict(evidence)
    developer = {'assignment_id': '2' * 32, 'provider_profile': 'claude',
                 'state': 'BLOCKED', 'error_code': code,
                 'usage': None if usage is None else dict(usage),
                 'artifact': None, 'execution': execution}
    if created_at is not None:
        developer['created_at'] = created_at
    return developer


def _record(developer, task_id=TASK):
    return {'task_id': task_id, 'state': 'PM_RESPONDED', 'developer': developer}


def _auth_record(created_at, task_id=TASK):
    return _record(_developer(AUTH, created_at=created_at), task_id)


def _pass_record():
    return _record(_developer(None, evidence=CLI_USAGE, usage=TOKENS,
                              usage_source='CLI_REPORTED'), OTHER_TASK)


class _TaskListStore:
    """Stored Task records over a real TaskStore's worker observations.

    ``fail_hold`` makes only the auth hold write fail, as a store error would;
    ``list_error`` makes the Task listing fail.
    """

    def __init__(self, inner, records=(), *, fail_hold=False, list_error=None):
        self.inner = inner
        self.records = {record['task_id']: copy.deepcopy(record) for record in records}
        self.fail_hold = fail_hold
        self.list_error = list_error

    def task_ids(self):
        if self.list_error is not None:
            raise self.list_error
        return sorted(self.records)

    def get(self, task_id):
        if task_id not in self.records:
            raise LLMToolError('task not found')
        return copy.deepcopy(self.records[task_id])

    def get_worker_observations(self):
        return self.inner.get_worker_observations()

    def record_worker_observation(self, **observation):
        if (self.fail_hold and
                observation.get('evidence_sha256') == quota.AUTH_HOLD_EVIDENCE_SHA256):
            raise LLMToolError('synthetic hold write failure')
        return self.inner.record_worker_observation(**observation)


class _RacingStore(task_store.TaskStore):
    """A TaskStore that records an auth hold right after one observation read.

    This is the ordering of #3840 F1: the ordinary observation's hold check
    has read the view, then another run records an auth hold, then the
    ordinary observation writes.
    """

    race = False

    def get_worker_observations(self):
        view = super().get_worker_observations()
        if self.race:
            self.race = False
            quota.record_auth_hold(self)
        return view


# -- the route -------------------------------------------------------------


class RouteAuthCodeTests(unittest.TestCase):
    """The parsed CLI result's api_error_status alone decides the code."""

    def setUp(self):
        self.route = ClaudeRoute({'executable': 'claude'})

    def envelope(self, **updates):
        value = {'type': 'result', 'subtype': 'success', 'is_error': True,
                 'session_id': SESSION, 'result': f'Provider prose {PROSE}.',
                 'num_turns': 1, 'duration_ms': 3323}
        value.update(updates)
        return json.dumps(value).encode('utf-8')

    def status_code(self, **updates):
        parsed = self.route.parse_output(self.envelope(**updates), PROSE.encode(), '')
        with self.assertRaises(RouteError) as caught:
            self.route.validate_status(parsed)
        return caught.exception

    def test_401_and_403_are_the_auth_code_with_no_provider_text(self):
        for status in (401, 403):
            with self.subTest(status=status):
                exc = self.status_code(api_error_status=status)
                self.assertEqual(exc.code, AUTH)
                for value in (str(exc), repr(exc.args), repr(exc.observed_facts),
                              repr(exc.progress), repr(exc.blocked_reason),
                              repr(exc.provider_evidence)):
                    self.assertNotIn(PROSE, value)
                self.assertEqual(exc.observed_facts, {})
                self.assertIsNone(exc.progress)
                self.assertIsNone(exc.blocked_reason)

    def test_any_other_or_no_status_stays_status_failed(self):
        cases = ({'api_error_status': 400}, {'api_error_status': 404},
                 {'api_error_status': 500}, {'api_error_status': None},
                 {'api_error_status': True}, {'api_error_status': '401'},
                 {'api_error_status': 401.0}, {},
                 # Only an error result counts; free text never does.
                 {'api_error_status': 401, 'is_error': False, 'subtype': 'error_api'},
                 {'result': 'HTTP 401 login expired'})
        for updates in cases:
            with self.subTest(updates=updates):
                self.assertEqual(self.status_code(**updates).code, 'CLAUDE_STATUS_FAILED')

    def test_a_done_result_is_never_refused(self):
        parsed = self.route.parse_output(
            self.envelope(is_error=False, api_error_status=401), b'', '')
        self.assertEqual(parsed['status'], 'DONE')
        self.route.validate_status(parsed)

    def test_quota_fallback_is_unchanged(self):
        parsed = self.route.parse_output(b'not-json', b'usage limit reached', '')
        self.assertFalse(self.route.provider_auth_refused(parsed))
        with self.assertRaises(RouteError) as caught:
            self.route.validate_status(parsed)
        self.assertEqual(caught.exception.code, 'CLAUDE_QUOTA_EXHAUSTED')


# -- the real delegate: record, print and observation --------------------


class AuthRefusalDelegateTests(evidence_harness.ClaudeFailureEvidenceTests):
    """The real run_route, delegate and TaskStore with a fake 401/403 CLI result."""

    def setUp(self):
        patcher = mock.patch.object(worker_dispatch, 'repository_config', return_value=REPO)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _auth_run(self, status):
        process = evidence_harness._process(
            1, evidence_harness._cli(subtype='success', is_error=True, num_turns=1,
                                     api_error_status=status,
                                     result=f'API error {status}: {PROSE}.'),
            f'{PROSE} stderr line'.encode())
        printed_err = io.StringIO()
        with contextlib.redirect_stderr(printed_err):
            store, developer = self._assert_failure(
                process, AUTH,
                {'subtype': 'SUCCESS', 'is_error': True, 'num_turns': 1,
                 'duration_ms': 4321, 'process_exit_code': 1})
        self.assertNotIn(PROSE, printed_err.getvalue())
        return store, developer

    def test_401_and_403_record_the_auth_code_and_keep_no_provider_text(self):
        for status in (401, 403):
            with self.subTest(status=status):
                store, developer = self._auth_run(status)
                record = store.get(evidence_harness._TASK_ID)
                # Neither the reply nor stderr is kept, in any field.
                self.assertNotIn('reported', developer)
                self.assertNotIn('stderr_excerpt', developer)
                self.assertNotIn(PROSE, json.dumps(record))
                shown = io.StringIO()
                cli.run_task_show(SimpleNamespace(task_id=evidence_harness._TASK_ID),
                                  store=store, stdout=shown)
                self.assertNotIn(PROSE, shown.getvalue())
                # The record proves the run did no work: retry-start admits it
                # as account-side (it does not use up a start retry).
                self.assertTrue(start_failure.is_account_side_failure(developer))
                # The observation is the fixed hold; nothing from the reply.
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(wa.observe(store, record), AUTH)
                self.assertNotIn(PROSE, out.getvalue())
                entry = store.get_worker_observations()[WORKER][wa.QUOTA_LAYER]
                self.assertEqual((entry['status'], entry['source'], entry['evidence_sha256']),
                                 ('FAIL', 'LOCAL_OBSERVATION',
                                  quota.AUTH_HOLD_EVIDENCE_SHA256))
                raw = (Path(store.root) / task_store.WORKER_AVAILABILITY_NAME).read_text(
                    encoding='utf-8')
                self.assertNotIn(PROSE, raw)
                self.assertNotIn(evidence_harness._TASK_ID, raw)
                self.assertEqual(wa.quota_refusal(store, WORKER), wa.REFUSAL_CODE)

    def test_other_or_no_status_is_status_failed_and_holds_nothing(self):
        for fields in ({'api_error_status': 500}, {}):
            with self.subTest(fields=fields):
                store, developer = self._assert_failure(
                    evidence_harness._process(
                        1, evidence_harness._cli(subtype='success', is_error=True,
                                                 num_turns=1, **fields)),
                    'CLAUDE_STATUS_FAILED',
                    {'subtype': 'SUCCESS', 'is_error': True, 'num_turns': 1,
                     'duration_ms': 4321, 'process_exit_code': 1})
                record = store.get(evidence_harness._TASK_ID)
                self.assertIsNone(wa.observe(store, record))
                entry = store.get_worker_observations()[WORKER][wa.QUOTA_LAYER]
                self.assertEqual(entry['status'], 'UNKNOWN')
                self.assertIsNone(entry['observed_at'])
                self.assertFalse(wa.fresh_quota_fail(store, WORKER))
                self.assertIsNone(wa.quota_refusal(store, WORKER))


# -- the hold, the gate and the recovery ----------------------------------


class _StoreCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / 'tasks'
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        self.store = task_store.TaskStore(self.root)
        self.policy_path = worker_policy_fixture.install(self)
        for target, name, value in ((worker_dispatch, 'repository_config', REPO),
                                    (task_completion, '_trusted_slug', REPO['slug'])):
            patcher = mock.patch.object(target, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = _now()

    def quota_entry(self, store=None):
        store = self.store if store is None else store
        return store.get_worker_observations()[WORKER][wa.QUOTA_LAYER]

    def recover(self, store=None, *, created_at=None):
        created = created_at or _stamp(_now() - timedelta(seconds=30))
        return wa.record_owner_recovery(
            self.store if store is None else store, WORKER, RELAY_URL,
            github_get=mock.Mock(return_value=_comment(created)))

    def run_checked(self, store=None):
        """The real `task delegate` entry for Claude, up to (not into) the launch."""
        args = SimpleNamespace(task_id=TASK, provider='claude', mode='direct',
                               selection_source='PM', pm_session=None, owner_ref=None,
                               executor_task='d6-task')
        with mock.patch('llmtool.pm_caller.check_caller'), \
                mock.patch('llmtool.load_hold.refusal', return_value=None), \
                mock.patch.object(cli, 'run_task_delegate', return_value=0) as delegate:
            try:
                result = cli.run_task_delegate_checked(
                    args, store=self.store if store is None else store)
            except LLMToolError as error:
                result = error
        return result, delegate


class AuthHoldGateTests(_StoreCase):
    def test_hold_refuses_dispatch_before_launch_until_recovery(self):
        record = _auth_record(_stamp(self.now - timedelta(minutes=3)))
        self.assertEqual(wa.observe(self.store, record,
                                    now=self.now - timedelta(minutes=2)), AUTH)
        result, delegate = self.run_checked()
        self.assertIsInstance(result, LLMToolError)
        self.assertTrue(str(result).startswith(wa.REFUSAL_CODE))
        delegate.assert_not_called()
        self.assertTrue(wa.fresh_quota_fail(self.store, WORKER))
        # The worker recovery command releases it.
        outcome = self.recover()
        self.assertEqual(outcome['after']['status'], 'PASS')
        self.assertFalse(wa.fresh_quota_fail(self.store, WORKER))
        result, delegate = self.run_checked()
        self.assertEqual(result, 0)
        delegate.assert_called_once()

    def test_hold_holds_fixed_values_within_the_store_maximum_age(self):
        quota.record_auth_hold(self.store, now=self.now)
        entry = self.quota_entry()
        self.assertEqual(entry['evidence_sha256'], quota.AUTH_HOLD_EVIDENCE_SHA256)
        self.assertEqual(entry['source'], 'LOCAL_OBSERVATION')
        observed = datetime.strptime(entry['observed_at'], '%Y-%m-%dT%H:%M:%SZ')
        until = datetime.strptime(entry['fresh_until'], '%Y-%m-%dT%H:%M:%SZ')
        self.assertEqual(until - observed,
                         timedelta(days=task_store.WORKER_AVAILABILITY_MAX_AGE_DAYS))
        # Other workers are not held.
        for other in ('agy', 'opencode-developer', 'claude-reviewer'):
            self.assertFalse(wa.fresh_quota_fail(self.store, other))

    def test_aged_out_hold_keeps_the_gate_closed_until_recovery(self):
        # #3840 F2: the stored observation ages out; the gate stays closed.
        quota.record_auth_hold(self.store, now=self.now - timedelta(days=31))
        entry = self.quota_entry()
        self.assertEqual(entry['status'], 'UNKNOWN')
        self.assertTrue(quota.is_auth_hold(entry))
        self.assertTrue(wa.fresh_quota_fail(self.store, WORKER))
        self.assertEqual(wa.quota_refusal(self.store, WORKER), wa.REFUSAL_CODE)
        result, delegate = self.run_checked()
        self.assertIsInstance(result, LLMToolError)
        delegate.assert_not_called()
        self.recover()
        self.assertFalse(wa.fresh_quota_fail(self.store, WORKER))
        self.assertIsNone(wa.quota_refusal(self.store, WORKER))

    def test_ordinary_observation_never_replaces_a_hold(self):
        for age in (timedelta(minutes=1), timedelta(days=31)):
            with self.subTest(age=age):
                quota.record_auth_hold(self.store, now=self.now - age)
                hold = self.quota_entry()
                self.assertEqual(wa.observe(self.store, _pass_record(), now=self.now),
                                 wa.AVAILABLE)
                self.assertEqual(self.quota_entry(), hold)
                self.assertTrue(wa.fresh_quota_fail(self.store, WORKER))

    def test_hold_recorded_between_check_and_write_is_kept(self):
        # #3840 F1: the hold check and the ordinary write are one guarded write.
        cases = ('no entry', 'fresh PASS', 'expired FAIL')
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary).resolve() / 'tasks'
                os.mkdir(root, 0o700)
                store = _RacingStore(root)
                if case == 'fresh PASS':
                    wa.observe(store, _pass_record(), now=self.now - timedelta(minutes=5))
                elif case == 'expired FAIL':
                    store.record_worker_observation(
                        worker_key=WORKER, layer=wa.QUOTA_LAYER, status='FAIL',
                        observed_at=_stamp(self.now - timedelta(hours=2)),
                        fresh_until=_stamp(self.now - timedelta(hours=1)),
                        source='LOCAL_OBSERVATION', evidence_sha256='c' * 64)
                store.race = True
                self.assertEqual(wa.observe(store, _pass_record(), now=self.now),
                                 wa.AVAILABLE)
                self.assertFalse(store.race)
                entry = self.quota_entry(store)
                self.assertTrue(quota.is_auth_hold(entry))
                self.assertEqual(entry['status'], 'FAIL')
                self.assertTrue(wa.fresh_quota_fail(store, WORKER))

    def test_ordinary_observations_without_a_hold_are_written_as_before(self):
        wa.observe(self.store, _pass_record(), now=self.now - timedelta(minutes=10))
        self.assertEqual(self.quota_entry()['status'], 'PASS')
        quota_stop = _record(_developer('CLAUDE_QUOTA_EXHAUSTED',
                                        evidence={'condition': 'QUOTA_EXHAUSTED'}))
        self.assertEqual(wa.observe(self.store, quota_stop, now=self.now), wa.QUOTA_EXHAUSTED)
        entry = self.quota_entry()
        self.assertEqual((entry['status'], entry['fresh_until']),
                         ('FAIL', _stamp(self.now + wa.FRESH_FOR)))
        self.assertFalse(quota.is_auth_hold(entry))
        self.assertEqual(wa.quota_refusal(self.store, WORKER), wa.REFUSAL_CODE)
        # An expired quota FAIL never refuses, unlike an aged-out hold.
        wa.observe(self.store, quota_stop, now=self.now - timedelta(minutes=31))
        self.assertIsNone(wa.quota_refusal(self.store, WORKER))


class AuthHoldWriteFailureTests(_StoreCase):
    """PR 3911 v92 F1: the hold write fails after the Task is marked refused."""

    def test_refused_task_still_holds_until_recovery(self):
        created = _stamp(self.now - timedelta(minutes=3))
        store = _TaskListStore(self.store, [_record(None)], fail_hold=True)

        def delegate():
            # The Task is marked refused first, as run_task_claude_delegate does.
            store.records[TASK]['developer'] = _developer(AUTH, created_at=created)
            return 1
        self.assertEqual(cli._with_quota_observation(store, TASK, delegate), 1)
        # The hold write failed: no observation was stored.
        self.assertIsNone(self.quota_entry()['observed_at'])
        self.assertEqual(wa.quota_refusal(store, WORKER), wa.REFUSAL_CODE)
        refusal, _basis = cli._quota_gate(store, 'claude', owner_assignment_ref=None,
                                          policy_task_id='d6-task')
        self.assertEqual(refusal, wa.REFUSAL_CODE)
        result, launch = self.run_checked(store)
        self.assertIsInstance(result, LLMToolError)
        launch.assert_not_called()
        # An ordinary observation after the refusal is not a recovery.
        wa.observe(store, _pass_record(), now=self.now)
        self.assertEqual(wa.quota_refusal(store, WORKER), wa.REFUSAL_CODE)
        # The recovery command records the recovery and releases the worker.
        self.recover(store)
        self.assertIsNone(wa.quota_refusal(store, WORKER))
        result, launch = self.run_checked(store)
        self.assertEqual(result, 0)
        launch.assert_called_once()

    def test_unlistable_tasks_fail_closed_for_claude_only(self):
        store = _TaskListStore(self.store, list_error=OSError('store unavailable'))
        self.assertTrue(wa.fresh_quota_fail(store, WORKER))
        self.assertFalse(wa.fresh_quota_fail(store, 'agy'))
        self.assertFalse(wa.fresh_quota_fail(_TaskListStore(self.store), WORKER))


class RecoveryOrderingTests(_StoreCase):
    """PR 3918 F1: a recovery from before the start, or its second, never covers it."""

    def write_recovery(self, at):
        self.store.record_worker_observation(
            worker_key=WORKER, layer=quota.AUTH_RECOVERY_LAYER, status='PASS',
            observed_at=_stamp(at), fresh_until=_stamp(at + timedelta(days=30)),
            source='AUTHORIZED_OPERATION',
            evidence_sha256=hashlib.sha256(RELAY_URL.encode('utf-8')).hexdigest())

    def test_only_a_recovery_strictly_after_the_start_covers_it(self):
        start = self.now - timedelta(minutes=10)
        store = _TaskListStore(self.store, [_auth_record(_stamp(start))])
        for at in (start - timedelta(seconds=1), start):
            with self.subTest(at=_stamp(at)):
                self.write_recovery(at)
                self.assertTrue(wa.fresh_quota_fail(store, WORKER))
                self.assertEqual(wa.quota_refusal(store, WORKER), wa.REFUSAL_CODE)
        self.write_recovery(start + timedelta(seconds=1))
        self.assertFalse(wa.fresh_quota_fail(store, WORKER))
        self.assertIsNone(wa.quota_refusal(store, WORKER))

    def test_a_quota_observation_after_the_start_is_no_recovery(self):
        start = self.now - timedelta(minutes=10)
        store = _TaskListStore(self.store, [_auth_record(_stamp(start))])
        wa.observe(store, _pass_record(), now=self.now)
        self.assertEqual(self.quota_entry()['status'], 'PASS')
        self.assertEqual(wa.quota_refusal(store, WORKER), wa.REFUSAL_CODE)

    def test_recovery_relay_from_the_start_second_is_stale(self):
        start = self.now - timedelta(minutes=10)
        store = _TaskListStore(self.store, [_auth_record(_stamp(start))])
        for created in (start - timedelta(seconds=1), start):
            with self.subTest(created=_stamp(created)):
                with self.assertRaises(LLMToolError) as caught:
                    self.recover(store, created_at=_stamp(created))
                self.assertEqual(str(caught.exception), 'WORKER_QUOTA_RECOVERY_STALE')
                self.assertEqual(wa.quota_refusal(store, WORKER), wa.REFUSAL_CODE)
        self.recover(store, created_at=_stamp(start + timedelta(seconds=1)))
        self.assertIsNone(wa.quota_refusal(store, WORKER))

    def test_recovery_without_any_hold_is_still_refused(self):
        with self.assertRaises(LLMToolError) as caught:
            self.recover(_TaskListStore(self.store))
        self.assertEqual(str(caught.exception), 'WORKER_QUOTA_RECOVERY_NO_FAIL')


# -- retry-start ------------------------------------------------------------


def auth_failed_record(**developer_overrides):
    overrides = {'error_code': AUTH, 'claude_failure_evidence': dict(EVIDENCE),
                 'execution': dict(EXECUTION)}
    overrides.update(developer_overrides)
    return pure.start_failure_record(**overrides)


class AuthRetryChecksTests(unittest.TestCase):
    def test_an_empty_auth_refusal_passes_retry_checks_only(self):
        record = auth_failed_record()
        probe = pure.Probe()
        self.assertEqual(start_failure.record_checks(record), start_failure.Verdict(False, 2))
        self.assertEqual(start_failure.retry_checks(record), start_failure.Verdict(True, None))
        self.assertEqual(start_failure.classify(record, probe),
                         start_failure.Verdict(True, None))
        self.assertTrue(start_failure.is_account_side_failure(record['developer']))

    def test_the_same_evidence_rules_as_a_status_failure(self):
        cases = {
            'two turns': ({'claude_failure_evidence': dict(EVIDENCE, num_turns=2)}, 2),
            'not an error': ({'claude_failure_evidence': dict(EVIDENCE, is_error=False)}, 2),
            'usage': ({'usage': {'total_tokens': 10}}, 3),
            'session opened': ({'execution': dict(EXECUTION, native_session_id='s' * 36)}, 4),
        }
        for name, (change, check) in cases.items():
            with self.subTest(case=name):
                record = auth_failed_record(**change)
                self.assertEqual(start_failure.classify(record, pure.Probe()),
                                 start_failure.Verdict(False, check))
                self.assertFalse(start_failure.is_account_side_failure(record['developer']))

    def test_an_archived_auth_refusal_uses_no_start_retry(self):
        def counted(code):
            failed = auth_failed_record(error_code=code)['developer']
            retry_id = '5' * 32
            record = {
                'start_failures': [{
                    'failed_developer': failed, 'record_sha256': 'd' * 64,
                    'retry_assignment_id': retry_id, 'd6_head': pure.SOURCE,
                    'retried_at': '2026-12-09T00:00:00Z',
                    'pm_session_id': 'pm-auth-fixture'}],
                'dispatch_audit': [{
                    'attempt_id': '6' * 32, 'worker_key': WORKER,
                    'action': 'START_RETRY', 'decision': 'ALLOWED',
                    'reason_code': ('ACCOUNT_SIDE_START_RETRY'
                                    if start_failure.is_account_side_failure(failed)
                                    else 'OWNER_POLICY_ALLOWED'),
                    'policy_sha256': None, 'at': '2026-12-09T00:00:00Z',
                    'assignment_id': retry_id, 'source_sha': pure.SOURCE,
                    'contract_digest': 'e' * 64}],
            }
            return start_failure.count_true_start_retries(record, limit=2)
        self.assertEqual(counted(AUTH), 0)
        self.assertEqual(counted('CLAUDE_STATUS_FAILED'), 0)
        # A true start failure (not account-side) still counts.
        failed = pure.failed_developer(error_code='CLAUDE_CONFIG_INVALID')
        self.assertFalse(start_failure.is_account_side_failure(failed))


class AuthRetryStartTests(wired.TaskRetryStartTests):
    """The real retry-start command on a Task whose run ended CLAUDE_AUTH_REFUSED."""

    def auth_failed(self, record):
        failed = dict(record['developer'], error_code=AUTH,
                      claude_failure_evidence=dict(EVIDENCE),
                      execution={
                          'status': 'BLOCKED', 'native_session_id': None,
                          'process_exit_code': 1,
                          'stdout_sha256': wired._sha256('auth refusal output'),
                          'elapsed_ms': 3323, 'cleanup_status': 'CONFIRMED',
                          'usage_source': 'UNKNOWN', 'source_bytes': None,
                          'source_file_count': None, 'source_manifest_sha256': None})
        self.store.force(record['task_id'], developer=failed)
        return self.store.get(record['task_id'])

    def real_gate(self):
        # The harness replaces the quota gate; these tests run the real one.
        return mock.patch.object(cli.worker_availability, 'quota_refusal',
                                 quota.quota_refusal)

    def recovered_view(self, developer):
        start = datetime.strptime(developer['created_at'], '%Y-%m-%dT%H:%M:%SZ')
        empty = {'status': 'UNKNOWN', 'observed_at': None, 'fresh_until': None,
                 'source': None, 'evidence_sha256': None}
        at = _stamp(start + timedelta(seconds=1))
        return {WORKER: {
            wa.QUOTA_LAYER: dict(empty),
            quota.AUTH_RECOVERY_LAYER: {
                'status': 'PASS', 'observed_at': at, 'fresh_until': at,
                'source': 'AUTHORIZED_OPERATION', 'evidence_sha256': 'f' * 64}}}

    def test_retry_is_refused_before_launch_while_held(self):
        record = self.auth_failed(self.started_task())
        with self.real_gate():
            error = self.assert_refused(record['task_id'], wa.REFUSAL_CODE)
        self.assertIn('the account did not answer', str(error))

    def test_retry_after_recovery_uses_no_start_retry(self):
        record = self.auth_failed(self.started_task())
        self.store.get_worker_observations = lambda: self.recovered_view(record['developer'])
        with self.real_gate():
            status, _route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        retried = self.store.get(record['task_id'])
        self.assert_retried(retried, record['developer'], record['completion'])
        self.assertEqual(cli._start_retry_count(retried), 0)
        start = [item for item in retried['dispatch_audit'] if item['action'] == 'START_RETRY']
        self.assertEqual(start[-1]['reason_code'],
                         start_failure.ACCOUNT_SIDE_RETRY_REASON_CODE)


def load_tests(loader, tests, pattern):
    # Run only this module's own tests, not the inherited harness tests.
    suite = unittest.TestSuite()
    for case in (RouteAuthCodeTests, AuthHoldGateTests, AuthHoldWriteFailureTests,
                 RecoveryOrderingTests, AuthRetryChecksTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    for case in (AuthRefusalDelegateTests, AuthRetryStartTests):
        for name in loader.getTestCaseNames(case):
            if name in case.__dict__:
                suite.addTest(case(name))
    return suite


if __name__ == '__main__':
    unittest.main()
