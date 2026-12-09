"""#3840: a Claude Developer start refused for login (API error status 401/403).

Covers:
- the route records the fixed CLAUDE_AUTH_REFUSED code only from the CLI
  result's structured api_error_status (401 or 403), never from text; every
  other status, no status and a quota stop keep their codes; a structured
  401/403 takes precedence over quota words in its reply or stderr (v91 F1);
- the real delegate path (fake CLI process, real run_route, real TaskStore in a
  temporary directory) stores and prints no provider reply text for it, and
  the worker observation holds none either;
- the auth hold refuses a new Claude Developer dispatch before launch until a
  recovery is recorded through record_owner_recovery, and is released by it;
- F1: an ordinary observation never replaces a hold, also when the hold is
  recorded between its read and its write (one guarded store write);
- F2: the hold's freshness is computed by the caller within the store's
  maximum age, and the hold keeps the gate closed after it reads UNKNOWN;
- a start that failed with the auth code is retried by task retry-start and
  does not use up a retry-start attempt;
- v92 F1 (PR 3911): when the hold write fails, the real delegate still stores
  the refusal, unmarked; the dispatch gate then refuses before launch (also
  while its own write of the missing hold fails), an ordinary outcome records
  the hold instead of covering the refusal, and only a recorded recovery
  releases the worker; other stored failures never refuse;
- v91 F1 (PR 3918): the delegate writes the hold before the refusal record and
  marks the record (error_cause CLAUDE_AUTH_HOLD_RECORDED) only when that hold
  was written. Coverage is that mark, never an observation time: a PASS
  recorded after the assignment (same second) and before the refusal, with
  the hold write failing, leaves the gate closed until a hold and a recovery.

Test data rule (Owner #763 A): no password-, API-key-, token- or other
credential-shaped string appears here. The provider text is a plain marker
word; no screen function is touched. Every store lives in a temporary directory.
"""

import contextlib
import copy
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import start_failure
from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool import worker_availability as wa
from llmtool import worker_availability_quota as waq
from llmtool.developer_routes import ClaudeRoute, RouteError
from llmtool.developer_routes import claude as claude_module
from llmtool.errors import LLMToolError

import test_claude_failure_evidence as evidence
import test_start_failure as pure
import test_status_failed_retry_start_3232 as status_pure
import test_start_failure_account_side_3662 as account_side
import test_task_retry_start as wired
import test_worker_quota_recovery as recovery
import worker_policy_fixture

try:
    import review_trust_fixture
except ImportError:  # pragma: no cover - package-style test run
    from tests import review_trust_fixture

AUTH = start_failure.AUTH_REFUSAL_CODE
MARK = start_failure.AUTH_HOLD_RECORDED_CAUSE
WORKER = 'claude-developer'
SESSION = '12345678-1234-4234-8234-123456789abc'
PROSE = evidence._PROSE
CLI_USAGE = {'basis': 'CLI_USAGE', 'accepted': True}
AUTH_EVIDENCE = {'subtype': 'SUCCESS', 'is_error': True, 'num_turns': 1,
                 'duration_ms': 1800, 'process_exit_code': 1}


def _envelope(**fields):
    obj = {'type': 'result', 'subtype': 'success', 'is_error': True,
           'session_id': SESSION, 'result': f'Failed to sign in {PROSE}.',
           'num_turns': 1, 'duration_ms': 1800}
    obj.update(fields)
    return json.dumps(obj).encode('utf-8')


class RouteAuthClassificationTests(unittest.TestCase):
    """Only the structured api_error_status decides an auth refusal."""

    def setUp(self):
        self.route = ClaudeRoute({'executable': 'claude'})

    def refusal(self, stdout, stderr=b''):
        parsed = self.route.parse_output(stdout, stderr, '')
        with self.assertRaises(RouteError) as caught:
            self.route.validate_status(parsed)
        return caught.exception

    def test_401_and_403_give_the_auth_code_without_text(self):
        self.assertEqual(claude_module.AUTH_API_ERROR_STATUSES, frozenset((401, 403)))
        for status in (401, 403):
            with self.subTest(status=status):
                exc = self.refusal(_envelope(api_error_status=status),
                                   f'{PROSE} sign in again'.encode())
                self.assertEqual(exc.code, AUTH)
                # An empty excerpt: run_route then keeps no stderr text.
                self.assertEqual(exc.stderr_excerpt, '')
                for value in (str(exc), repr(exc.args), repr(exc.observed_facts),
                              repr(exc.progress), repr(exc.blocked_reason),
                              repr(exc.provider_evidence)):
                    self.assertNotIn(PROSE, value)
                # The structured CLI fields stay; they hold no text.
                self.assertEqual(self.route.cli_fields,
                                 {'subtype': 'SUCCESS', 'is_error': True,
                                  'num_turns': 1, 'duration_ms': 1800})

    def test_other_or_no_status_stays_status_failed(self):
        cases = ({'api_error_status': 500}, {'api_error_status': 400},
                 {'api_error_status': 404}, {'api_error_status': True},
                 {'api_error_status': '401'}, {'api_error_status': 401.0},
                 {'api_error_status': None}, {})
        for fields in cases:
            with self.subTest(fields=repr(fields)):
                self.assertEqual(self.refusal(_envelope(**fields)).code,
                                 'CLAUDE_STATUS_FAILED')

    def test_text_never_decides(self):
        # Login words in the reply or stderr, with no structured status.
        exc = self.refusal(_envelope(result='401 unauthorized, sign in again'),
                           b'401 unauthorized')
        self.assertEqual(exc.code, 'CLAUDE_STATUS_FAILED')

    def test_a_401_that_is_not_an_error_result_is_not_refused(self):
        parsed = self.route.parse_output(
            _envelope(is_error=False, api_error_status=401,
                      modelUsage={'claude-test-1': {'outputTokens': 2}}), b'', '')
        self.assertEqual(parsed['status'], 'DONE')
        self.route.validate_status(parsed)
        self.assertFalse(self.route.provider_auth_refused(parsed))

    def test_quota_stops_are_unchanged(self):
        parsed = self.route.parse_output(_envelope(api_error_status=429), b'', '')
        self.assertTrue(self.route.quota_exhausted(parsed, b''))
        self.assertTrue(self.route.provider_quota_reported(parsed))
        self.assertFalse(self.route.provider_auth_refused(parsed))
        fallback = self.route.parse_output(b'not-json', b'usage limit reached', '')
        self.assertFalse(self.route.provider_auth_refused(fallback))
        with self.assertRaises(RouteError) as caught:
            self.route.validate_status(fallback)
        self.assertEqual(caught.exception.code, 'CLAUDE_QUOTA_EXHAUSTED')

    def test_a_401_is_not_a_quota_stop(self):
        parsed = self.route.parse_output(_envelope(api_error_status=401), b'', '')
        self.assertFalse(self.route.quota_exhausted(parsed, b''))
        self.assertFalse(self.route.provider_quota_reported(parsed))

    def test_v91_f1_auth_status_takes_precedence_over_quota_text(self):
        # A structured 401/403 whose result or stderr also carries quota words
        # is an auth refusal, never a quota stop (run_route asks quota first).
        for status in (401, 403):
            for result, stderr in (('usage limit reached', b''),
                                   (f'{PROSE} sign in again', b'rate limit'),
                                   ('quota exceeded', b'usage limit reached')):
                with self.subTest(status=status, result=result, stderr=stderr):
                    parsed = self.route.parse_output(
                        _envelope(api_error_status=status, result=result), stderr, '')
                    self.assertFalse(self.route.quota_exhausted(parsed, stderr))
                    self.assertFalse(self.route.provider_quota_reported(parsed))
                    exc = self.refusal(_envelope(api_error_status=status, result=result),
                                       stderr)
                    self.assertEqual(exc.code, AUTH)
                    self.assertEqual(exc.stderr_excerpt, '')
        # Control: the same quota text with any other or no status stays a quota stop.
        for fields in ({'api_error_status': 500}, {'api_error_status': 429}, {}):
            with self.subTest(control=repr(fields)):
                parsed = self.route.parse_output(
                    _envelope(result='usage limit reached', **fields), b'', '')
                self.assertTrue(self.route.quota_exhausted(parsed, b''))
                parsed = self.route.parse_output(_envelope(**fields), b'rate limit', '')
                self.assertTrue(self.route.quota_exhausted(parsed, b'rate limit'))

    def test_the_kept_reply_is_dropped(self):
        route = cli._DiagnosedClaudeRoute({'executable': 'claude'})
        parsed = route.parse_output(_envelope(api_error_status=401), b'', '')
        self.assertIsNotNone(route.parsed_cli_result)
        with self.assertRaises(RouteError):
            route.validate_status(parsed)
        self.assertIsNone(route.parsed_cli_result)
        # A status failure keeps it, as before.
        parsed = route.parse_output(_envelope(api_error_status=500), b'', '')
        with self.assertRaises(RouteError):
            route.validate_status(parsed)
        self.assertIsNotNone(route.parsed_cli_result)


class DelegateAuthRecordTests(evidence.ClaudeFailureEvidenceTests):
    """The real delegate path with a fake CLI result (see test_claude_failure_evidence)."""

    @classmethod
    def setUpClass(cls):
        # The fixtures that module's setUpModule starts, for this class only.
        super().setUpClass()
        review_trust_fixture.start_module()
        worker_policy_fixture.start_module()

    @classmethod
    def tearDownClass(cls):
        worker_policy_fixture.stop_module()
        review_trust_fixture.stop_module()
        super().tearDownClass()

    def _auth_run(self, status):
        process = evidence._process(
            1, evidence._cli(subtype='success', is_error=True, num_turns=1,
                             duration_ms=1800, api_error_status=status),
            f'{PROSE} sign in again'.encode())
        code, store, printed = self._run(process)
        return code, store, printed

    def test_401_and_403_are_recorded_with_the_auth_code(self):
        for status in (401, 403):
            with self.subTest(status=status):
                code, store, printed = self._auth_run(status)
                self.assertEqual(code, 1)
                developer = store.get(evidence._TASK_ID)['developer']
                self.assertEqual((developer['state'], developer['error_code']),
                                 ('BLOCKED', AUTH))
                self.assertEqual(developer['execution']['status'], 'BLOCKED')
                self.assertEqual(developer[evidence._EVIDENCE], AUTH_EVIDENCE)
                # v91 F1: the hold was written first, and the record says so.
                self.assertEqual(developer.get('error_cause'), MARK)
                self.assertTrue(start_failure.is_auth_hold(self.quota_entry(store), WORKER))
                self.assertEqual(start_failure.unrecorded_auth_refusals(store, WORKER), [])
                self.assertEqual(self._gate(store), wa.REFUSAL_CODE)

    def test_v91_f1_auth_with_quota_text_is_recorded_as_the_auth_hold(self):
        # The real run_route path: quota words in the reply and stderr do not
        # turn a structured 401/403 into an expiring quota hold.
        for status in (401, 403):
            with self.subTest(status=status):
                process = evidence._process(
                    1, evidence._cli(subtype='success', is_error=True, num_turns=1,
                                     duration_ms=1800, api_error_status=status,
                                     result=f'{PROSE} usage limit reached'),
                    f'{PROSE} rate limit'.encode())
                code, store, printed = self._run(process)
                self.assertEqual(code, 1)
                record = store.get(evidence._TASK_ID)
                developer = record['developer']
                self.assertEqual((developer['state'], developer['error_code']),
                                 ('BLOCKED', AUTH))
                self.assertNotIn('reported', developer)
                self.assertFalse(developer.get('stderr_excerpt'))
                self.assertEqual(wa.observe(store, record), AUTH)
                entry = store.get_worker_observations()[WORKER][wa.QUOTA_LAYER]
                self.assertTrue(start_failure.is_auth_hold(entry, WORKER))
                self.assertEqual(waq._parse_strict_utc(entry['fresh_until']) -
                                 waq._parse_strict_utc(entry['observed_at']),
                                 wa.MAX_RESET_WINDOW)
                sidecar = (store.root / task_store.WORKER_AVAILABILITY_NAME).read_text()
                for text in (json.dumps(record), printed, sidecar):
                    self.assertNotIn(PROSE, text)

    def test_no_provider_text_is_stored_observed_or_printed(self):
        code, store, printed = self._auth_run(401)
        self.assertEqual(code, 1)
        record = store.get(evidence._TASK_ID)
        developer = record['developer']
        self.assertNotIn('reported', developer)
        self.assertFalse(developer.get('stderr_excerpt'))
        shown = io.StringIO()
        self.assertEqual(cli.run_task_show(SimpleNamespace(task_id=evidence._TASK_ID),
                                           store=store, stdout=shown), 0)
        observed_out = io.StringIO()
        with contextlib.redirect_stdout(observed_out):
            self.assertEqual(wa.observe(store, record), AUTH)
        sidecar = (store.root / task_store.WORKER_AVAILABILITY_NAME).read_bytes()
        for text in (json.dumps(record), printed, shown.getvalue(),
                     observed_out.getvalue(), sidecar.decode('utf-8')):
            self.assertNotIn(PROSE, text)
            self.assertNotIn('sign in again', text)
        self.assertEqual(observed_out.getvalue(), '')
        entry = store.get_worker_observations()[WORKER][wa.QUOTA_LAYER]
        self.assertEqual(set(entry), {'status', 'observed_at', 'fresh_until', 'source',
                                      'evidence_sha256'})
        # The evidence is the fixed hold digest of the entry's own fields only.
        self.assertEqual(entry['evidence_sha256'], start_failure.auth_hold_evidence(
            WORKER, entry['observed_at'], entry['fresh_until']))
        self.assertTrue(wa.fresh_quota_fail(store, WORKER))

    def test_other_status_and_quota_records_are_unchanged(self):
        for fields, code in (({'api_error_status': 500}, 'CLAUDE_STATUS_FAILED'),
                             ({}, 'CLAUDE_STATUS_FAILED')):
            with self.subTest(fields=fields):
                status, store, _printed = self._run(evidence._process(
                    1, evidence._cli(subtype='error_during_execution', is_error=True,
                                     **fields)))
                self.assertEqual(status, 1)
                record = store.get(evidence._TASK_ID)
                self.assertEqual(record['developer']['error_code'], code)
                self.assertIsNone(wa.observe(store, record))
                self.assertFalse(
                    (store.root / task_store.WORKER_AVAILABILITY_NAME).exists())
                self.assertFalse(wa.fresh_quota_fail(store, WORKER))
        status, store, _printed = self._run(evidence._process(
            1, evidence._cli(subtype='error_during_execution', is_error=True,
                             api_error_status=429)))
        record = store.get(evidence._TASK_ID)
        self.assertEqual(record['developer']['error_code'], 'CLAUDE_QUOTA_EXHAUSTED')
        self.assertEqual(wa.observe(store, record), wa.QUOTA_EXHAUSTED)
        entry = store.get_worker_observations()[WORKER][wa.QUOTA_LAYER]
        self.assertEqual(entry['status'], 'FAIL')
        self.assertEqual(waq._parse_strict_utc(entry['fresh_until']) -
                         waq._parse_strict_utc(entry['observed_at']), wa.FRESH_FOR)
        self.assertFalse(start_failure.is_auth_hold(entry, WORKER))

    def _gate(self, store):
        refusal, _basis = cli._quota_gate(store, 'claude', owner_assignment_ref=None,
                                          policy_task_id=None)
        return refusal

    @contextlib.contextmanager
    def _failing_observation_writes(self, *, hold_only=False):
        """Make the delegate store's observation writes fail (hold writes only, or all).

        The store's real write runs for any other observation; ``calls`` names
        each attempt HOLD or OTHER. No screen or production check is touched.
        """
        calls = []
        real = task_store.TaskStore.record_worker_observation

        def write(store, **observation):
            try:
                hold = observation.get('evidence_sha256') == start_failure.auth_hold_evidence(
                    WORKER, observation.get('observed_at'), observation.get('fresh_until'))
            except Exception:
                hold = False
            calls.append('HOLD' if hold else 'OTHER')
            if hold or not hold_only:
                raise LLMToolError('WORKER_AVAILABILITY_UNAVAILABLE')
            return real(store, **observation)

        with mock.patch.object(evidence._MutatingStore, 'record_worker_observation', new=write):
            yield calls

    def _recover(self, store, hold):
        comment_time = wa._stamp(waq._parse_strict_utc(hold['observed_at']) +
                                 timedelta(seconds=1))
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with mock.patch.object(recovery.task_completion, '_trusted_slug',
                               return_value=recovery.REPO['slug']):
            return wa.record_owner_recovery(
                store, WORKER, recovery.VALID_RELAY_URL, now=now,
                github_get=mock.Mock(return_value=recovery._make_comment(
                    worker=WORKER, created_at=comment_time, updated_at=comment_time)))

    @staticmethod
    def _available():
        return recovery._record(recovery._developer(
            'claude', None, CLI_USAGE, recovery.TOKENS, recovery.REPORTED))

    def test_v92_f1_a_failed_hold_write_still_refuses_until_recovery(self):
        # Every hold write fails: the one before the refusal record and observe's.
        with self._failing_observation_writes() as calls:
            code, store, _printed = self._auth_run(401)
            self.assertEqual(code, 1)
            self.assertEqual(calls, ['HOLD'])
            record = store.get(evidence._TASK_ID)
            self.assertEqual(record['developer']['error_code'], AUTH)
            # Stored, but not marked as held.
            self.assertNotIn('error_cause', record['developer'])
            with self.assertRaises(LLMToolError):
                wa.observe(store, record)
            self.assertIsNone(self.quota_entry(store)['observed_at'])
            # The stored observations alone would leave the worker dispatchable.
            self.assertFalse(wa.fresh_quota_fail(store, WORKER))
            self.assertIsNone(wa.quota_refusal(store, WORKER))
            # The dispatch gate still refuses before launch, also while its own
            # write of the missing hold keeps failing.
            self.assertEqual(self._gate(store), wa.REFUSAL_CODE)
            self.assertEqual(self._gate(store), wa.REFUSAL_CODE)
            self.assertEqual(calls, ['HOLD'] * 4)
        self.assertIsNone(self.quota_entry(store)['observed_at'])
        self.assertNotIn('error_cause', store.get(evidence._TASK_ID)['developer'])
        # An ordinary outcome cannot cover the refusal: its write records the
        # hold, and the refusal read before that write is then marked.
        available = self._available()
        self.assertEqual(wa.observe(store, available), wa.AVAILABLE)
        hold = self.quota_entry(store)
        self.assertTrue(start_failure.is_auth_hold(hold, WORKER))
        self.assertEqual(store.get(evidence._TASK_ID)['developer'].get('error_cause'), MARK)
        self.assertEqual(self._gate(store), wa.REFUSAL_CODE)
        self.assertEqual(self.quota_entry(store), hold)
        # Only a recorded recovery releases the worker.
        result = self._recover(store, hold)
        self.assertEqual(result['after']['source'], 'AUTHORIZED_OPERATION')
        self.assertIsNone(self._gate(store))
        # Later ordinary outcomes land as before once the refusal is covered.
        self.assertEqual(wa.observe(store, available), wa.AVAILABLE)
        self.assertEqual(self.quota_entry(store)['source'], 'LOCAL_OBSERVATION')
        self.assertFalse(start_failure.is_auth_hold(self.quota_entry(store), WORKER))
        self.assertIsNone(self._gate(store))
        sidecar = (store.root / task_store.WORKER_AVAILABILITY_NAME).read_text()
        self.assertNotIn(PROSE, sidecar)
        self.assertNotIn(PROSE, json.dumps(store.get(evidence._TASK_ID)))

    def test_v91_f1_a_pass_before_the_refusal_never_covers_it(self):
        # v91 F1: a PASS recorded after the assignment (in the same second or
        # later) and before the 401, then the hold write fails. No observation
        # time may count as coverage; the gate stays closed until recovery.
        written = []

        def pass_then_refuse(argv, cwd, env, timeout):
            # The run is in flight: its Developer is assigned, not yet refused.
            # Another Claude outcome records a PASS through the real write path.
            observations = task_store.TaskStore(Path(cwd).parent / 'tasks')
            written.append(wa.observe(observations, self._available()))
            return 1, evidence._cli(subtype='success', is_error=True, num_turns=1,
                                    duration_ms=1800, api_error_status=401), b''
        pass_then_refuse.last_cleanup_status = 'CONFIRMED'

        with self._failing_observation_writes(hold_only=True) as calls:
            code, store, _printed = self._run(pass_then_refuse)
            self.assertEqual(code, 1)
            self.assertEqual(written, [wa.AVAILABLE])
            self.assertEqual(calls, ['HOLD'])
            developer = store.get(evidence._TASK_ID)['developer']
            self.assertEqual(developer['error_code'], AUTH)
            self.assertNotIn('error_cause', developer)
            stored_pass = self.quota_entry(store)
            self.assertEqual((stored_pass['status'], stored_pass['source']),
                             ('PASS', 'LOCAL_OBSERVATION'))
            self.assertFalse(start_failure.is_auth_hold(stored_pass, WORKER))
            # The PASS is at or after the assignment time the old check compared.
            self.assertGreaterEqual(waq._parse_strict_utc(stored_pass['observed_at']),
                                    waq._parse_strict_utc(developer['created_at']))
            # The stored PASS alone would allow dispatch; the gate does not.
            self.assertIsNone(wa.quota_refusal(store, WORKER))
            self.assertTrue(start_failure.auth_refusal_unrecorded(store, WORKER))
            self.assertEqual(self._gate(store), wa.REFUSAL_CODE)
            self.assertEqual(self._gate(store), wa.REFUSAL_CODE)
            self.assertEqual(calls, ['HOLD'] * 3)
            self.assertEqual(self.quota_entry(store), stored_pass)
            self.assertNotIn('error_cause', store.get(evidence._TASK_ID)['developer'])
        # Once its hold write lands, the gate writes the hold over that exact
        # PASS, marks the refusal it read first, and still refuses.
        self.assertEqual(self._gate(store), wa.REFUSAL_CODE)
        hold = self.quota_entry(store)
        self.assertTrue(start_failure.is_auth_hold(hold, WORKER))
        self.assertEqual(store.get(evidence._TASK_ID)['developer'].get('error_cause'), MARK)
        self.assertEqual(self._gate(store), wa.REFUSAL_CODE)
        self.assertEqual(self.quota_entry(store), hold)
        # Ordinary outcomes do not replace the hold; only a recovery ends it.
        self.assertEqual(wa.observe(store, self._available()), wa.AVAILABLE)
        self.assertEqual(self.quota_entry(store), hold)
        self._recover(store, hold)
        self.assertIsNone(self._gate(store))
        self.assertEqual(wa.observe(store, self._available()), wa.AVAILABLE)
        self.assertFalse(start_failure.is_auth_hold(self.quota_entry(store), WORKER))
        self.assertIsNone(self._gate(store))

    def test_v91_f1_a_stored_hold_marks_the_refusal_at_the_gate(self):
        # The hold lands only after the refusal was stored unmarked (observe's
        # write): the gate reads the refusal, then the hold, and marks it.
        with self._failing_observation_writes(hold_only=True):
            code, store, _printed = self._auth_run(403)
        self.assertEqual(code, 1)
        self.assertNotIn('error_cause', store.get(evidence._TASK_ID)['developer'])
        with mock.patch.object(waq, 'mark_auth_refusals'):
            # observe's own mark is skipped here, so only the gate can mark.
            self.assertEqual(wa.observe(store, store.get(evidence._TASK_ID)), AUTH)
        hold = self.quota_entry(store)
        self.assertTrue(start_failure.is_auth_hold(hold, WORKER))
        self.assertNotIn('error_cause', store.get(evidence._TASK_ID)['developer'])
        self.assertEqual(self._gate(store), wa.REFUSAL_CODE)
        self.assertEqual(store.get(evidence._TASK_ID)['developer'].get('error_cause'), MARK)
        self.assertEqual(self.quota_entry(store), hold)
        self._recover(store, hold)
        self.assertIsNone(self._gate(store))

    def test_v92_f1_other_stored_failures_do_not_refuse(self):
        for fields in ({'api_error_status': 500}, {'api_error_status': 429}, {}):
            with self.subTest(fields=fields):
                status, store, _printed = self._run(evidence._process(
                    1, evidence._cli(subtype='error_during_execution', is_error=True,
                                     **fields)))
                self.assertEqual(status, 1)
                self.assertIsNone(self._gate(store))
                self.assertFalse(
                    (store.root / task_store.WORKER_AVAILABILITY_NAME).exists())

    @staticmethod
    def quota_entry(store):
        return store.get_worker_observations()[WORKER][wa.QUOTA_LAYER]


class _RaceStore:
    """A real TaskStore whose first observation read lets an auth hold land after it."""

    def __init__(self, store, inject):
        self.store = store
        self.inject = inject
        self.writes = []

    def get_worker_observations(self):
        view = self.store.get_worker_observations()
        if self.inject is not None:
            inject, self.inject = self.inject, None
            inject()
        return view

    def record_worker_observation(self, **observation):
        try:
            result = self.store.record_worker_observation(**observation)
        except LLMToolError as exc:
            self.writes.append(str(exc))
            raise
        self.writes.append('WRITTEN')
        return result


class AuthHoldTests(recovery._StoreCase):
    """The hold, its gate, its recovery and its guard against ordinary writes."""

    def auth(self, now=None):
        return self.observe('claude', AUTH, now=now)

    def available(self, now=None, store=None):
        record = recovery._record(recovery._developer(
            'claude', None, CLI_USAGE, recovery.TOKENS, recovery.REPORTED))
        return wa.observe(store or self.store, record, now=now or self.now)

    def quota_stop(self, now=None, store=None):
        record = recovery._record(recovery._developer(
            'claude', 'CLAUDE_QUOTA_EXHAUSTED', recovery.QUOTA))
        return wa.observe(store or self.store, record, now=now or self.now)

    def run_checked(self):
        args = SimpleNamespace(task_id=recovery.TASK, provider='claude', pm_session=None,
                               owner_ref=None, executor_task=None)
        with mock.patch('llmtool.pm_caller.check_caller'), \
                mock.patch('llmtool.load_hold.refusal', return_value=None), \
                mock.patch.object(cli, '_auto_direct_replacement',
                                  side_effect=lambda args, store: args), \
                mock.patch.object(cli, 'run_task_delegate', return_value=0) as delegate:
            try:
                return cli.run_task_delegate_checked(args, store=self.store), delegate
            except LLMToolError as error:
                return error, delegate

    def assert_refused_before_launch(self):
        self.assertTrue(wa.fresh_quota_fail(self.store, WORKER))
        self.assertEqual(wa.quota_refusal(self.store, WORKER), wa.REFUSAL_CODE)
        refusal, _basis = cli._quota_gate(self.store, 'claude',
                                          owner_assignment_ref=None, policy_task_id=None)
        self.assertEqual(refusal, wa.REFUSAL_CODE)
        result, delegate = self.run_checked()
        self.assertIsInstance(result, LLMToolError)
        self.assertTrue(str(result).startswith(wa.REFUSAL_CODE), str(result))
        delegate.assert_not_called()

    def assert_released(self):
        self.assertFalse(wa.fresh_quota_fail(self.store, WORKER))
        self.assertIsNone(wa.quota_refusal(self.store, WORKER))
        result, delegate = self.run_checked()
        self.assertEqual(result, 0)
        delegate.assert_called_once()

    def recover(self, comment_minutes_ago=2):
        comment_time = wa._stamp(self.now - timedelta(minutes=comment_minutes_ago))
        comment = recovery._make_comment(worker=WORKER, created_at=comment_time,
                                         updated_at=comment_time)
        return wa.record_owner_recovery(self.store, WORKER, recovery.VALID_RELAY_URL,
                                        now=self.now,
                                        github_get=mock.Mock(return_value=comment))

    def hold(self):
        return self.quota(WORKER)

    def test_hold_shape_and_caller_computed_freshness(self):
        # F2: the caller computes fresh_until within the store's maximum age.
        self.assertEqual(wa.MAX_RESET_WINDOW,
                         timedelta(days=task_store.WORKER_AVAILABILITY_MAX_AGE_DAYS))
        observed = self.now - timedelta(minutes=10)
        self.assertEqual(self.auth(now=observed), AUTH)
        entry = self.hold()
        self.assertEqual((entry['status'], entry['source']), ('FAIL', 'LOCAL_OBSERVATION'))
        self.assertEqual(entry['observed_at'], wa._stamp(observed))
        self.assertEqual(entry['fresh_until'], wa._stamp(observed + wa.MAX_RESET_WINDOW))
        self.assertTrue(start_failure.is_auth_hold(entry, WORKER))
        # Only this worker is held.
        for other in ('agy', 'opencode-developer', 'gw-agent', 'claude-reviewer'):
            self.assertEqual(self.quota(other)['status'], 'UNKNOWN')
            self.assertFalse(wa.fresh_quota_fail(self.store, other))

    def test_dispatch_is_refused_before_launch_until_recovery(self):
        self.auth(now=self.now - timedelta(minutes=10))
        self.assert_refused_before_launch()
        result = self.recover()
        self.assertEqual(result['after']['status'], 'PASS')
        self.assertEqual(result['after']['source'], 'AUTHORIZED_OPERATION')
        self.assert_released()

    def test_a_comment_older_than_the_hold_does_not_release_it(self):
        self.auth(now=self.now - timedelta(minutes=10))
        before = self.hold()
        with self.assertRaises(LLMToolError) as caught:
            self.recover(comment_minutes_ago=20)
        self.assertEqual(str(caught.exception), 'WORKER_QUOTA_RECOVERY_STALE')
        self.assertEqual(self.hold(), before)
        self.assert_refused_before_launch()

    def test_f2_hold_keeps_the_gate_closed_after_it_ages_out(self):
        self.auth(now=self.now - wa.MAX_RESET_WINDOW - timedelta(days=1))
        entry = self.hold()
        # The store reads the expired FAIL as UNKNOWN; the gate still holds.
        self.assertEqual(entry['status'], 'UNKNOWN')
        self.assertTrue(start_failure.is_auth_hold(entry, WORKER))
        self.assert_refused_before_launch()
        # Ordinary outcomes still do not replace it.
        self.assertEqual(self.available(), wa.AVAILABLE)
        self.assertEqual(self.hold(), entry)
        self.assert_refused_before_launch()
        # Only a recorded recovery ends it.
        self.recover()
        self.assertEqual(self.hold()['status'], 'PASS')
        self.assert_released()

    def test_ordinary_outcomes_never_replace_a_hold(self):
        self.auth(now=self.now - timedelta(minutes=10))
        entry = self.hold()
        self.assertEqual(self.available(), wa.AVAILABLE)
        self.assertEqual(self.quota_stop(), wa.QUOTA_EXHAUSTED)
        self.assertEqual(self.hold(), entry)
        self.assert_refused_before_launch()

    def test_a_new_auth_refusal_replaces_a_pass(self):
        self.available(now=self.now - timedelta(minutes=20))
        self.auth(now=self.now - timedelta(minutes=10))
        self.assertTrue(start_failure.is_auth_hold(self.hold(), WORKER))
        self.assert_refused_before_launch()

    def test_a_new_auth_refusal_replaces_a_quota_stop(self):
        self.quota_stop(now=self.now - timedelta(minutes=20))
        self.auth(now=self.now - timedelta(minutes=10))
        self.assertTrue(start_failure.is_auth_hold(self.hold(), WORKER))
        self.assert_refused_before_launch()

    def assert_race_keeps_the_hold(self, ordinary, *, refused_writes):
        """F1: the hold lands after the ordinary observation read its entry."""
        race = _RaceStore(self.store, lambda: self.auth(now=self.now))
        self.assertIsNotNone(ordinary(store=race))
        # Each guarded write was refused by the store; none was written.
        self.assertEqual(race.writes, ['WORKER_AVAILABILITY_CHANGED'] * refused_writes)
        entry = self.hold()
        self.assertTrue(start_failure.is_auth_hold(entry, WORKER))
        self.assertEqual(entry['observed_at'], wa._stamp(self.now))
        self.assert_refused_before_launch()

    def test_f1_race_with_no_entry_create_only(self):
        self.assert_race_keeps_the_hold(self.available, refused_writes=1)

    def test_f1_race_with_a_fresh_entry_expected(self):
        self.available(now=self.now - timedelta(minutes=5))
        self.assert_race_keeps_the_hold(self.quota_stop, refused_writes=1)

    def test_f1_race_with_an_expired_entry_each_stored_status(self):
        # The expired PASS reads UNKNOWN; PASS, FAIL and UNKNOWN are each refused.
        self.available(now=self.now - timedelta(hours=2))
        self.assert_race_keeps_the_hold(self.available, refused_writes=3)

    def test_f1_control_without_a_hold_the_ordinary_write_lands(self):
        race = _RaceStore(self.store, None)
        self.assertEqual(self.available(store=race), wa.AVAILABLE)
        self.assertEqual(race.writes, ['WRITTEN'])
        self.assertEqual(self.hold()['status'], 'PASS')
        self.assertEqual(self.quota_stop(store=race), wa.QUOTA_EXHAUSTED)
        self.assertEqual(race.writes, ['WRITTEN', 'WRITTEN'])
        self.assertEqual(self.hold()['status'], 'FAIL')
        self.assertFalse(start_failure.is_auth_hold(self.hold(), WORKER))

    def test_quota_stop_is_recorded_and_gated_as_before(self):
        observed = self.now - timedelta(minutes=10)
        self.assertEqual(self.quota_stop(now=observed), wa.QUOTA_EXHAUSTED)
        entry = self.hold()
        self.assertEqual(entry['status'], 'FAIL')
        self.assertEqual(entry['fresh_until'], wa._stamp(observed + wa.FRESH_FOR))
        self.assertFalse(start_failure.is_auth_hold(entry, WORKER))
        self.assert_refused_before_launch()
        # An expired ordinary quota FAIL lapses as before.
        self.quota_stop(now=self.now - timedelta(minutes=31))
        self.assertEqual(self.hold()['status'], 'UNKNOWN')
        self.assert_released()

    def test_status_failure_records_nothing(self):
        self.assertIsNone(self.observe('claude', 'CLAUDE_STATUS_FAILED'))
        self.assertFalse(self.sidecar().exists())
        self.assert_released()

    def test_auth_code_on_another_route_is_not_a_hold(self):
        for profile, worker in (('agy', 'agy'), ('opencode', 'opencode-developer'),
                                ('gw-agent', 'gw-agent')):
            with self.subTest(profile=profile):
                self.observe(profile, AUTH)
                self.assertEqual(self.quota(worker)['status'], 'UNKNOWN')
        self.assertEqual(self.hold()['status'], 'UNKNOWN')


class AuthHoldMarkerTests(unittest.TestCase):
    def test_only_the_exact_marker_is_a_hold(self):
        at, until = '2026-12-01T00:00:00Z', '2026-12-31T00:00:00Z'
        hold = {'status': 'FAIL', 'observed_at': at, 'fresh_until': until,
                'source': 'LOCAL_OBSERVATION',
                'evidence_sha256': start_failure.auth_hold_evidence(WORKER, at, until)}
        self.assertTrue(start_failure.is_auth_hold(hold, WORKER))
        self.assertTrue(start_failure.is_auth_hold(dict(hold, status='UNKNOWN'), WORKER))
        for label, value, worker in (
                ('other worker', hold, 'agy'),
                ('pass', dict(hold, status='PASS'), WORKER),
                ('recovery source', dict(hold, source='AUTHORIZED_OPERATION'), WORKER),
                ('other time', dict(hold, observed_at='2026-12-01T00:00:01Z'), WORKER),
                ('other end', dict(hold, fresh_until='2026-12-30T00:00:00Z'), WORKER),
                ('other digest', dict(hold, evidence_sha256='0' * 64), WORKER),
                ('absent', {'status': 'UNKNOWN', 'observed_at': None,
                            'fresh_until': None, 'source': None,
                            'evidence_sha256': None}, WORKER),
                ('not a dict', None, WORKER), ('no worker', hold, None)):
            with self.subTest(case=label):
                self.assertFalse(start_failure.is_auth_hold(value, worker))


class _TaskList:
    """A store-shaped stub: fixed Task records, a bound developer write, no observation."""

    def __init__(self, records):
        self.records = records
        self.updates = []

    def task_ids(self):
        return list(self.records)

    def get(self, task_id):
        return copy.deepcopy(self.records[task_id])

    def record_worker_observation(self, **_observation):
        raise AssertionError('no observation write expected')

    def compare_and_update(self, task_id, *, expected, **changes):
        if self.records[task_id].get('developer') != expected['developer']:
            raise LLMToolError('TASK_STORE_CONFLICT')
        self.updates.append(task_id)
        self.records[task_id].update(copy.deepcopy(changes))


class UnrecordedAuthRefusalTests(unittest.TestCase):
    """v91 F1: coverage is the stored mark only; no observation time is read."""

    @staticmethod
    def developer(**fields):
        return dict({'provider_profile': 'claude', 'state': 'BLOCKED', 'error_code': AUTH,
                     'assignment_id': 'a' * 32, 'created_at': '2026-12-01T00:00:00Z'},
                    **fields)

    def store(self):
        return _TaskList({
            't1': {'developer': self.developer()},
            't2': {'developer': self.developer(error_cause=MARK)},
            't3': {'developer': self.developer(error_code='CLAUDE_STATUS_FAILED')},
            't4': {'developer': self.developer(provider_profile='agy')},
            't5': {'developer': None, 'start_failures': [
                {'failed_developer': self.developer(assignment_id='b' * 32)}]},
            't6': {'developer': self.developer(error_cause='OTHER_CAUSE')},
            't7': {'developer': self.developer(error_code='CLAUDE_QUOTA_EXHAUSTED')},
        })

    def test_only_unmarked_auth_refusals_are_listed(self):
        store = self.store()
        found = start_failure.unrecorded_auth_refusals(store, WORKER)
        self.assertEqual([(task_id, current) for task_id, _developer, current in found],
                         [('t1', True), ('t5', False), ('t6', True)])
        self.assertTrue(start_failure.auth_refusal_unrecorded(store, WORKER))
        for worker in ('agy', 'opencode-developer', 'gw-agent', 'claude-reviewer'):
            self.assertEqual(start_failure.unrecorded_auth_refusals(store, worker), [])
        # A store that does not list, read and record is never scanned.
        self.assertEqual(start_failure.unrecorded_auth_refusals(object(), WORKER), [])
        marked_only = _TaskList({'t2': {'developer': self.developer(error_cause=MARK)}})
        self.assertFalse(start_failure.auth_refusal_unrecorded(marked_only, WORKER))

    def test_marking_binds_the_record_read_and_skips_archived(self):
        store = self.store()
        waq.mark_auth_refusals(store, start_failure.unrecorded_auth_refusals(store, WORKER))
        self.assertEqual(store.updates, ['t1', 't6'])
        self.assertEqual(store.records['t1']['developer']['error_cause'], MARK)
        # Only the archived refusal, which cannot be marked, stays unrecorded.
        self.assertEqual([task_id for task_id, _d, _c in
                          start_failure.unrecorded_auth_refusals(store, WORKER)], ['t5'])

    def test_a_record_changed_after_the_read_is_not_marked(self):
        store = self.store()
        refusals = start_failure.unrecorded_auth_refusals(store, WORKER)
        store.records['t1']['developer'] = self.developer(assignment_id='c' * 32)
        waq.mark_auth_refusals(store, refusals)
        self.assertEqual(store.updates, ['t6'])
        self.assertNotIn('error_cause', store.records['t1']['developer'])
        self.assertIn('t1', [task_id for task_id, _d, _c in
                             start_failure.unrecorded_auth_refusals(store, WORKER)])


def auth_failed_record(**developer_overrides):
    return status_pure.status_failed_record(
        **dict({'error_code': AUTH, 'claude_failure_evidence': dict(AUTH_EVIDENCE)},
               **developer_overrides))


class AuthRetryChecksTests(unittest.TestCase):
    def test_an_empty_auth_refusal_passes_retry_checks_only(self):
        record = auth_failed_record()
        self.assertEqual(start_failure.record_checks(record), start_failure.Verdict(False, 2))
        self.assertEqual(start_failure.retry_checks(record), start_failure.Verdict(True, None))
        self.assertEqual(start_failure.classify(record, pure.Probe()),
                         start_failure.Verdict(True, None))

    def test_refusals_match_the_status_failure_rules(self):
        cases = {
            'two turns': ({'claude_failure_evidence': dict(AUTH_EVIDENCE, num_turns=2)}, 2),
            'not an error': ({'claude_failure_evidence': dict(AUTH_EVIDENCE,
                                                              is_error=False)}, 2),
            'no evidence': ({'claude_failure_evidence': None}, 2),
            'usage': ({'usage': {'total_tokens': 10}}, 3),
            'changed files': ({'changed_files': ['src.py']}, 3),
            'session opened': ({'execution': dict(status_pure.EXECUTION,
                                                  native_session_id='s' * 36)}, 4),
        }
        for name, (change, check) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(start_failure.classify(auth_failed_record(**change),
                                                        pure.Probe()),
                                 start_failure.Verdict(False, check))
        self.assertEqual(start_failure.classify(auth_failed_record(),
                                                pure.Probe(result=False)),
                         start_failure.Verdict(False, 6))

    def test_an_auth_refusal_is_account_side_and_spends_no_attempt(self):
        auth = auth_failed_record()['developer']
        self.assertTrue(start_failure.is_account_side_failure(auth))
        self.assertFalse(start_failure.is_account_side_failure(
            dict(auth, claude_failure_evidence=dict(AUTH_EVIDENCE, num_turns=2))))
        retry_ids = [task_store.new_id() for _ in range(2)]
        stored = [account_side._archive(dict(auth, assignment_id=task_store.new_id()),
                                        retry_id) for retry_id in retry_ids]
        audit = [account_side._allowed_audit(retry_id) for retry_id in retry_ids]
        self.assertEqual(cli._start_retry_count(
            {'start_failures': stored, 'dispatch_audit': audit}), 0)


class AuthRetryStartTests(wired.TaskRetryStartTests):
    """The real retry-start command on a Task whose run ended CLAUDE_AUTH_REFUSED."""

    def auth_failed(self, record, **extra):
        failed = dict(record['developer'], error_code=AUTH,
                      claude_failure_evidence=dict(AUTH_EVIDENCE),
                      execution={
                          'status': 'BLOCKED', 'native_session_id': None,
                          'process_exit_code': 1,
                          'stdout_sha256': wired._sha256('auth refusal output'),
                          'elapsed_ms': 1800, 'cleanup_status': 'CONFIRMED',
                          'usage_source': 'UNKNOWN', 'source_bytes': None,
                          'source_file_count': None, 'source_manifest_sha256': None})
        failed.update(extra)
        self.store.force(record['task_id'], developer=failed)
        return self.store.get(record['task_id'])

    def test_auth_refusal_with_no_work_is_retried(self):
        record = self.auth_failed(self.started_task())
        status, _route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        after = self.store.get(record['task_id'])
        self.assert_retried(after, record['developer'], record['completion'])
        self.assertEqual(cli._start_retry_count(after), 0)

    def test_auth_refusals_never_use_up_a_retry_start_attempt(self):
        record = self.started_task()
        # More auth retries than the per-Task start allowance; each is admitted.
        for _ in range(cli.worker_dispatch.MAX_START_RETRIES_PER_TASK + 1):
            record = self.auth_failed(self.store.get(record['task_id']))
            status, _route = self.retry(record['task_id'],
                                        route=wired.Route(error='CLAUDE_CONFIG_INVALID'))
            self.assertEqual(status, 1)
            self.assertEqual(cli._start_retry_count(self.store.get(record['task_id'])), 0)

    def test_auth_refusal_after_two_turns_refuses_check_2(self):
        record = self.auth_failed(self.started_task(),
                                  claude_failure_evidence=dict(AUTH_EVIDENCE, num_turns=2))
        error = self.assert_refused(record['task_id'], 'START_RETRY_NOT_START_FAILURE')
        self.assertIn('check 2', str(error))

    def test_auth_hold_refuses_retry_start_until_recovery(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        observations = task_store.TaskStore(Path(temp.name).resolve() / 'tasks')
        self.store.get_worker_observations = observations.get_worker_observations
        record = self.auth_failed(self.started_task())
        now = datetime.now(timezone.utc).replace(microsecond=0)
        hold_record = {'task_id': record['task_id'], 'developer': record['developer']}
        self.assertEqual(wa.observe(observations, hold_record,
                                    now=now - timedelta(minutes=10)), AUTH)
        with mock.patch.object(cli.worker_availability, 'quota_refusal', waq.quota_refusal):
            self.assert_refused(record['task_id'], wa.REFUSAL_CODE)
            comment_time = wa._stamp(now - timedelta(minutes=2))
            with mock.patch.object(recovery.task_completion, '_trusted_slug',
                                   return_value=recovery.REPO['slug']):
                wa.record_owner_recovery(
                    observations, WORKER, recovery.VALID_RELAY_URL, now=now,
                    github_get=mock.Mock(return_value=recovery._make_comment(
                        worker=WORKER, created_at=comment_time,
                        updated_at=comment_time)))
            status, route = self.retry(record['task_id'])
        self.assertEqual(status, 0)
        self.assertEqual(len(route.requests), 1)


def load_tests(loader, tests, pattern):
    # Only this module's own tests, not the inherited ones of the reused harnesses.
    suite = unittest.TestSuite()
    for case in (RouteAuthClassificationTests, AuthHoldTests, AuthHoldMarkerTests,
                 UnrecordedAuthRefusalTests, AuthRetryChecksTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    for case in (DelegateAuthRecordTests, AuthRetryStartTests):
        for name in loader.getTestCaseNames(case):
            if name in case.__dict__:
                suite.addTest(case(name))
    return suite


if __name__ == '__main__':
    unittest.main()
