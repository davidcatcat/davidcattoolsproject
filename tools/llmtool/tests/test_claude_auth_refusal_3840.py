"""#3840: a Claude login refusal gets its own code and holds the worker.

A Claude CLI error result whose structured api_error_status is 401 or 403 is
recorded as CLAUDE_AUTH_REFUSED, not CLAUDE_STATUS_FAILED. Its quota-layer FAIL
holds claude-developer until a recovery is recorded through the existing
worker recovery command (record_owner_recovery), instead of the 30-minute
FRESH_FOR of a quota stop. Any other or no status, and a quota stop, are
recorded and gated as before. No provider reply text is kept. A structured
401/403 wins over quota words in the reply or stderr (v91 F1), and an ordinary
PASS or quota FAIL never replaces a live auth hold (v91 F2), also when the
auth refusal is recorded between its check and its write (v93 F1). The hold
keeps the gate closed after its stored observation ages out (v93 F2). The
refusal first records the hold as a marker in the worker's authentication
layer, which no ordinary observation writes, and only then in the quota layer,
so a first ordinary observation that raced the refusal into an empty store
cannot release it either (v91 F1), not even between the refusal's two writes:
no gate read after the marker's commit is ever open (v92 F1).

The record cases drive the real path of test_claude_failure_evidence: a fake
CLI process output through the real run_route, ClaudeRoute and
run_task_claude_delegate into a real TaskStore in a temporary directory. The
gate cases use a real TaskStore in a temporary directory; only the Owner policy
read and the GitHub comment read of the recovery are injected.

Test data rule (Owner #763 A): no password-, API-key-, token- or other
credential-shaped string. The provider text is a plain marker word. No screen
function is touched and no production check is disabled.
"""

from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import start_failure
from llmtool import task_completion
from llmtool import task_store
from llmtool import task_submission_cli
from llmtool import worker_availability as wa
from llmtool import worker_availability_quota as waq
from llmtool import worker_dispatch
from llmtool.developer_routes import RouteError
from llmtool.errors import LLMToolError
from llmtool.developer_routes import claude as claude_module

try:
    import test_claude_failure_evidence as harness
except ImportError:
    from tests import test_claude_failure_evidence as harness

AUTH = 'CLAUDE_AUTH_REFUSED'
WORKER = 'claude-developer'
PROSE = harness._PROSE
TASK = '1' * 32
SLUG = 'davidcatcat/davidcattoolsproject'
RELAY_URL = ('https://github.com/davidcatcat/davidcattoolsproject/'
             'issues/3840#issuecomment-6894474079')
MARKER = '<!-- activity: type=pm_progress actor=PM target=Owner status=ANSWERED -->'
ALLOWED = worker_dispatch.PolicyDecision(
    WORKER, True, 'OWNER_POLICY_ALLOWED', hashlib.sha256(b'policy fixture').hexdigest())


def setUpModule():
    harness.setUpModule()


def tearDownModule():
    harness.tearDownModule()


def _cli_error(status, **fields):
    """A Claude CLI error result after one turn; status harness._DROP omits it."""
    values = {'subtype': 'success', 'is_error': True, 'num_turns': 1,
              'duration_ms': 3323, 'api_error_status': status}
    values.update(fields)
    return harness._cli(**values)


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)


class RouteAuthDecisionTests(unittest.TestCase):
    """ClaudeRoute decides the code from the structured status field only."""

    def setUp(self):
        self.route = claude_module.ClaudeRoute({'executable': 'claude'})

    def refusal(self, stdout, stderr=b''):
        parsed = self.route.parse_output(stdout, stderr, '')
        self.assertFalse(self.route.quota_exhausted(parsed, stderr))
        with self.assertRaises(RouteError) as raised:
            self.route.validate_status(parsed)
        return raised.exception

    def test_401_and_403_give_the_auth_code(self):
        for status in (401, 403):
            with self.subTest(status=status):
                error = self.refusal(_cli_error(status), f'{PROSE} stderr'.encode())
                self.assertEqual(error.code, AUTH)
                self.assertEqual(error.code, claude_module.AUTH_REFUSAL_CODE)
                self.assertEqual(error.code, start_failure.AUTH_REFUSAL_CODE)
                # The empty excerpt keeps run_route from attaching the stderr tail.
                self.assertEqual(error.stderr_excerpt, '')
                self.assertNotIn(PROSE, str(error))
                self.assertNotIn(PROSE, repr(vars(error)))

    def test_the_kept_reply_is_dropped_for_an_auth_refusal(self):
        self.route.parsed_cli_result = {'type': 'result', 'result': PROSE}
        self.refusal(_cli_error(401))
        self.assertIsNone(self.route.parsed_cli_result)

    def test_any_other_or_no_status_stays_status_failed(self):
        cases = {
            'absent': _cli_error(harness._DROP),
            'null': _cli_error(None),
            '400': _cli_error(400),
            '404': _cli_error(404),
            '500': _cli_error(500),
            '529': _cli_error(529),
            'text 401': _cli_error('401'),
            'float 401': _cli_error(401.0),
            'bool': _cli_error(True),
            'list': _cli_error([401]),
            'not an error': _cli_error(401, subtype='error_during_execution',
                                       is_error=False),
        }
        for name, stdout in cases.items():
            with self.subTest(case=name):
                self.assertEqual(self.refusal(stdout).code, 'CLAUDE_STATUS_FAILED')

    def test_auth_words_in_provider_text_never_decide(self):
        stdout = _cli_error(500, result='login expired, authentication failed 401')
        error = self.refusal(stdout, b'HTTP 401 login expired, authentication failed')
        self.assertEqual(error.code, 'CLAUDE_STATUS_FAILED')

    def test_structured_401_or_403_wins_over_quota_words(self):
        # v91 F1: free provider text naming a quota never turns a structured
        # 401 or 403 into a quota stop; the auth code and suppression hold.
        texts = ('usage limit reached', 'rate limit hit', 'quota exceeded',
                 'service overloaded', 'spend limit reached')
        for status in (401, 403):
            for text in texts:
                for where in ('result', 'stderr', 'both'):
                    with self.subTest(status=status, text=text, where=where):
                        result = f'{PROSE} {text}' if where != 'stderr' else PROSE
                        stderr = (f'{PROSE} {text}'.encode() if where != 'result'
                                  else b'')
                        error = self.refusal(_cli_error(status, result=result), stderr)
                        self.assertEqual(error.code, AUTH)
                        self.assertEqual(error.stderr_excerpt, '')
                        self.assertNotIn(PROSE, repr(vars(error)))

    def test_quota_stops_are_unchanged(self):
        # A 429 result is a quota stop in run_route, before validate_status.
        parsed = self.route.parse_output(_cli_error(429), b'', '')
        self.assertTrue(self.route.quota_exhausted(parsed, b''))
        self.assertFalse(self.route.provider_auth_refused(parsed))
        # Any other status whose text names a usage limit is still a quota stop.
        for status in (500, None, harness._DROP):
            with self.subTest(status=status):
                parsed = self.route.parse_output(
                    _cli_error(status, result='usage limit reached'), b'', '')
                self.assertTrue(self.route.quota_exhausted(parsed, b''))
                parsed = self.route.parse_output(_cli_error(status), b'', '')
                self.assertTrue(self.route.quota_exhausted(parsed, b'rate limit hit'))
        # The quota-fallback result keeps its own code.
        parsed = self.route.parse_output(b'not json', b'usage limit reached', '')
        self.assertFalse(self.route.provider_auth_refused(parsed))
        with self.assertRaises(RouteError) as raised:
            self.route.validate_status(parsed)
        self.assertEqual(raised.exception.code, 'CLAUDE_QUOTA_EXHAUSTED')

    def test_a_successful_result_is_not_refused(self):
        parsed = self.route.parse_output(harness._cli(api_error_status=401), b'', '')
        self.assertIsNone(self.route.validate_status(parsed))


class AuthRefusalRecordTests(harness.ClaudeFailureEvidenceTests):
    """The real delegate records the auth code with structured evidence only."""

    EVIDENCE = {'subtype': 'SUCCESS', 'is_error': True, 'num_turns': 1,
                'duration_ms': 3323, 'process_exit_code': 1}

    def run_reply(self, status):
        return self._run(harness._process(1, _cli_error(status),
                                          f'{PROSE} stderr'.encode()))

    def test_a_401_or_403_reply_is_recorded_with_the_auth_code(self):
        for status in (401, 403):
            with self.subTest(status=status):
                code, store, printed = self.run_reply(status)
                self.assertEqual(code, 1)
                record = store.get(harness._TASK_ID)
                developer = record['developer']
                self.assertEqual((developer['state'], developer['error_code']),
                                 ('BLOCKED', AUTH))
                self.assertEqual(developer['execution']['status'], 'BLOCKED')
                self.assertIsNone(developer['execution']['native_session_id'])
                self.assertEqual(developer.get(harness._EVIDENCE), self.EVIDENCE)
                # No provider reply text or stderr tail is kept or printed.
                self.assertNotIn('reported', developer)
                self.assertNotIn('stderr_excerpt', developer)
                shown = io.StringIO()
                self.assertEqual(task_submission_cli.run_task_show(
                    SimpleNamespace(task_id=harness._TASK_ID), store=store,
                    stdout=shown), 0)
                for text in (json.dumps(record), printed, shown.getvalue()):
                    self.assertNotIn(PROSE, text)
                # It counts as account-side, so a retry never uses up an attempt.
                self.assertTrue(start_failure.is_account_side_failure(developer))

    def test_quota_words_in_a_401_reply_still_record_the_auth_code(self):
        # v91 F1 through the real run_route: quota words in the reply and in
        # stderr never decide the code, and no reply text is kept.
        stdout = _cli_error(401, result=f'{PROSE} usage limit reached')
        code, store, printed = self._run(harness._process(
            1, stdout, f'{PROSE} rate limit hit'.encode()))
        self.assertEqual(code, 1)
        record = store.get(harness._TASK_ID)
        developer = record['developer']
        self.assertEqual((developer['state'], developer['error_code']), ('BLOCKED', AUTH))
        self.assertNotIn('reported', developer)
        self.assertNotIn('stderr_excerpt', developer)
        self.assertNotIn('progress', developer)
        for text in (json.dumps(record), printed):
            self.assertNotIn(PROSE, text)

    def test_the_auth_record_holds_the_worker_without_reply_text(self):
        _code, store, _printed = self.run_reply(401)
        record = store.get(harness._TASK_ID)
        now = _now()
        self.assertEqual(wa.observe(store, record, now=now), wa.QUOTA_EXHAUSTED)
        entry = store.get_worker_observations()[WORKER][wa.QUOTA_LAYER]
        self.assertEqual(entry['status'], 'FAIL')
        self.assertEqual(entry['source'], 'LOCAL_OBSERVATION')
        self.assertEqual(entry['fresh_until'], wa._stamp(now + wa.MAX_RESET_WINDOW))
        self.assertNotIn(PROSE, json.dumps(entry))
        self.assertTrue(wa.fresh_quota_fail(store, WORKER))
        self.assertNotIn(PROSE, json.dumps(store.get_worker_observations()))

    def test_other_status_failures_are_recorded_as_before(self):
        for status in (500, harness._DROP):
            with self.subTest(status=status):
                code, store, _printed = self.run_reply(status)
                self.assertEqual(code, 1)
                developer = store.get(harness._TASK_ID)['developer']
                self.assertEqual((developer['state'], developer['error_code']),
                                 ('BLOCKED', 'CLAUDE_STATUS_FAILED'))
                self.assertEqual(developer.get(harness._EVIDENCE), self.EVIDENCE)
                # #2503: the final reply and stderr tail are still kept for the PM.
                self.assertIn(PROSE, developer['reported']['summary'])
                self.assertIn(PROSE, developer['stderr_excerpt'])
                # A status failure writes no quota observation, as before.
                self.assertIsNone(wa.observe(store, store.get(harness._TASK_ID),
                                             now=_now()))
                self.assertFalse(wa.fresh_quota_fail(store, WORKER))


def _developer(code, **extra):
    developer = {
        'assignment_id': '2' * 32, 'provider_profile': 'claude', 'state': 'BLOCKED',
        'error_code': code, 'usage': None, 'artifact': None,
        'reported': {'summary': f'Provider prose {PROSE}.'},
        'execution': {
            'status': 'BLOCKED', 'native_session_id': None, 'process_exit_code': 1,
            'stdout_sha256': 'e' * 64, 'elapsed_ms': 3700,
            'cleanup_status': 'CONFIRMED', 'usage_source': 'UNKNOWN',
            'source_bytes': None, 'source_file_count': None,
            'source_manifest_sha256': None},
    }
    developer.update(extra)
    return developer


def _comment(created):
    return {
        'id': 6894474079, 'html_url': RELAY_URL,
        'issue_url': f'https://api.github.com/repos/{SLUG}/issues/3840',
        'created_at': created, 'updated_at': created,
        'body': MARKER + '\n' + WORKER,
    }


class AuthHoldGateTests(unittest.TestCase):
    """The worker quota gate refuses after an auth record until a recovery."""

    def new_store(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve() / 'tasks'
        os.mkdir(root, 0o700)
        self.store = task_store.TaskStore(root)

    def setUp(self):
        self.new_store()
        for patcher in (
                mock.patch.object(worker_dispatch, 'evaluate', return_value=ALLOWED),
                mock.patch.object(task_completion, '_trusted_slug', return_value=SLUG)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = _now()

    def observe(self, code, now):
        record = {'task_id': TASK, 'state': 'PM_RESPONDED', 'developer': _developer(code)}
        return wa.observe(self.store, record, now=now)

    def quota(self):
        return self.store.get_worker_observations()[WORKER][wa.QUOTA_LAYER]

    def marker(self):
        return self.store.get_worker_observations()[WORKER][waq.AUTH_HOLD_LAYER]

    def refusals(self):
        return (wa.quota_refusal(self.store, WORKER),
                task_submission_cli._quota_gate(self.store, 'claude')[0])

    def test_auth_refusal_blocks_dispatch_past_the_quota_window(self):
        observed = self.now - timedelta(minutes=40)
        self.assertEqual(self.observe(AUTH, observed), wa.QUOTA_EXHAUSTED)
        self.assertEqual(self.quota()['status'], 'FAIL')
        self.assertEqual(self.quota()['fresh_until'],
                         wa._stamp(observed + wa.MAX_RESET_WINDOW))
        self.assertEqual(self.refusals(), (wa.REFUSAL_CODE, wa.REFUSAL_CODE))

    def test_recovery_releases_the_hold(self):
        self.observe(AUTH, self.now - timedelta(minutes=10))
        self.assertEqual(self.refusals(), (wa.REFUSAL_CODE, wa.REFUSAL_CODE))
        github_get = mock.Mock(return_value=_comment(
            wa._stamp(self.now - timedelta(minutes=2))))
        result = wa.record_owner_recovery(self.store, WORKER, RELAY_URL, now=self.now,
                                          github_get=github_get)
        github_get.assert_called_once_with('issues/comments/6894474079')
        self.assertEqual((result['before']['status'], result['after']['status']),
                         ('FAIL', 'PASS'))
        self.assertEqual(self.quota()['source'], 'AUTHORIZED_OPERATION')
        # v91 F1: the recovery also clears the authentication-layer marker.
        self.assertEqual((self.marker()['status'], self.marker()['source']),
                         ('PASS', 'AUTHORIZED_OPERATION'))
        self.assertFalse(waq.live_auth_hold(self.store, WORKER))
        self.assertEqual(self.refusals(), (None, None))

    def test_observation_keeps_no_reply_text(self):
        self.observe(AUTH, self.now)
        entry = self.quota()
        self.assertNotIn(PROSE, json.dumps(entry))
        expected = hashlib.sha256(json.dumps({
            'hold': AUTH, 'worker_key': WORKER}, sort_keys=True,
            separators=(',', ':')).encode('utf-8')).hexdigest()
        self.assertEqual(entry['evidence_sha256'], expected)
        self.assertEqual(entry['evidence_sha256'], waq.auth_hold_digest(WORKER))
        # v91 F1: the marker is the same fixed record in the authentication layer.
        self.assertEqual(waq.AUTH_HOLD_LAYER, 'authentication')
        self.assertEqual(self.marker(), entry)
        self.assertNotIn(PROSE, json.dumps(self.store.get_worker_observations()))

    def observe_ordinary(self, now):
        """A later PASS and a later quota FAIL of another claude Task."""
        passed = _developer(None, assignment_id='3' * 32, state='DEVELOPER_RESPONDED')
        passed['execution']['provider_evidence'] = {'basis': 'CLI_USAGE', 'accepted': True}
        results = []
        for offset, developer in enumerate((passed, _developer(
                'CLAUDE_QUOTA_EXHAUSTED', assignment_id='4' * 32))):
            record = {'task_id': '5' * 32, 'state': 'PM_RESPONDED',
                      'developer': developer}
            results.append(wa.observe(self.store, record,
                                      now=now + timedelta(seconds=offset)))
        return results

    def test_ordinary_observations_never_replace_a_live_auth_hold(self):
        # v91 F2: a later result of a Claude Task that was already running.
        self.observe(AUTH, self.now - timedelta(minutes=5))
        held = self.quota()
        self.assertEqual(self.observe_ordinary(self.now),
                         [wa.AVAILABLE, wa.QUOTA_EXHAUSTED])
        self.assertEqual(self.quota(), held)
        self.assertTrue(waq.live_auth_hold(self.store, WORKER))
        self.assertEqual(self.refusals(), (wa.REFUSAL_CODE, wa.REFUSAL_CODE))

    def test_a_newer_auth_refusal_renews_the_hold(self):
        self.observe(AUTH, self.now - timedelta(minutes=5))
        self.observe(AUTH, self.now)
        self.assertEqual(self.quota()['fresh_until'],
                         wa._stamp(self.now + wa.MAX_RESET_WINDOW))
        self.assertEqual(self.refusals(), (wa.REFUSAL_CODE, wa.REFUSAL_CODE))

    def test_ordinary_observations_resume_after_recovery(self):
        self.observe(AUTH, self.now - timedelta(minutes=10))
        github_get = mock.Mock(return_value=_comment(
            wa._stamp(self.now - timedelta(minutes=2))))
        wa.record_owner_recovery(self.store, WORKER, RELAY_URL, now=self.now,
                                 github_get=github_get)
        self.assertFalse(waq.live_auth_hold(self.store, WORKER))
        later = self.now + timedelta(seconds=10)
        self.observe_ordinary(later)
        entry = self.quota()
        self.assertEqual((entry['status'], entry['source']), ('FAIL', 'LOCAL_OBSERVATION'))
        self.assertEqual(entry['fresh_until'],
                         wa._stamp(later + timedelta(seconds=1) + wa.FRESH_FOR))
        self.assertNotEqual(entry['evidence_sha256'], waq.auth_hold_digest(WORKER))

    def test_an_ordinary_quota_fail_is_not_an_auth_hold(self):
        self.observe('CLAUDE_QUOTA_EXHAUSTED', self.now - timedelta(minutes=1))
        self.assertEqual(self.quota()['status'], 'FAIL')
        self.assertFalse(waq.live_auth_hold(self.store, WORKER))
        # So a later PASS replaces it exactly as before.
        passed = _developer(None, state='DEVELOPER_RESPONDED')
        passed['execution']['provider_evidence'] = {'basis': 'CLI_USAGE', 'accepted': True}
        wa.observe(self.store, {'task_id': TASK, 'developer': passed}, now=self.now)
        self.assertEqual(self.quota()['status'], 'PASS')
        self.assertEqual(self.refusals(), (None, None))

    def test_an_unreadable_layer_is_not_overwritten_by_an_ordinary_observation(self):
        store = mock.Mock(spec=['get_worker_observations', 'record_worker_observation'])
        store.get_worker_observations.side_effect = OSError('fixture')
        passed = _developer(None, state='DEVELOPER_RESPONDED')
        passed['execution']['provider_evidence'] = {'basis': 'CLI_USAGE', 'accepted': True}
        with mock.patch.object(wa, '_observe_route', return_value=None):
            self.assertEqual(wa.observe(store, {'task_id': TASK, 'developer': passed},
                                        now=self.now), wa.AVAILABLE)
            store.record_worker_observation.assert_not_called()
            # The auth refusal itself is still written: its marker first (v92 F1).
            record = {'task_id': TASK, 'developer': _developer(AUTH)}
            self.assertEqual(wa.observe(store, record, now=self.now), wa.QUOTA_EXHAUSTED)
        calls = store.record_worker_observation.call_args_list
        self.assertEqual([call.kwargs['layer'] for call in calls],
                         [waq.AUTH_HOLD_LAYER, wa.QUOTA_LAYER])
        for call in calls:
            self.assertEqual(call.kwargs['evidence_sha256'], waq.auth_hold_digest(WORKER))

    def test_a_malformed_view_is_not_overwritten_by_an_ordinary_observation(self):
        # v91 F1: a view without the worker's entry is not read as absence.
        store = mock.Mock(spec=['get_worker_observations', 'record_worker_observation'])
        store.get_worker_observations.return_value = {}
        passed = _developer(None, state='DEVELOPER_RESPONDED')
        passed['execution']['provider_evidence'] = {'basis': 'CLI_USAGE', 'accepted': True}
        with mock.patch.object(wa, '_observe_route', return_value=None):
            self.assertEqual(wa.observe(store, {'task_id': TASK, 'developer': passed},
                                        now=self.now), wa.AVAILABLE)
        store.record_worker_observation.assert_not_called()

    def test_a_first_ordinary_observation_is_still_written(self):
        # With no competing auth refusal an empty store takes the first write.
        self.assertEqual(self.observe_ordinary(self.now), [wa.AVAILABLE, wa.QUOTA_EXHAUSTED])
        entry = self.quota()
        self.assertEqual((entry['status'], entry['source']), ('FAIL', 'LOCAL_OBSERVATION'))
        self.assertEqual(self.marker()['status'], 'UNKNOWN')
        self.assertIsNone(self.marker()['observed_at'])
        self.assertFalse(waq.live_auth_hold(self.store, WORKER))

    def ordinary_developer(self, quota_fail):
        if quota_fail:
            return _developer('CLAUDE_QUOTA_EXHAUSTED', assignment_id='3' * 32)
        passed = _developer(None, assignment_id='3' * 32, state='DEVELOPER_RESPONDED')
        passed['execution']['provider_evidence'] = {'basis': 'CLI_USAGE', 'accepted': True}
        return passed

    def race_ordinary_pass(self, prior_observed, *, quota_fail=False, pause_auth=False):
        """v93 F1: an auth refusal is recorded between the check and the write.

        A prior ordinary quota FAIL is stored at ``prior_observed``; with None
        the store has no quota observation at all (v91 F1). The first read of
        the ordinary observation returns that view, but before the observation
        writes, the auth refusal is recorded through the real observe path.

        With ``pause_auth`` the auth refusal stops after its first committed
        store write and before its second (v92 F1); the ordinary observation
        then runs to its end from its earlier snapshot, and only then does the
        auth refusal's second write go in. After every committed store write,
        a view that holds an auth hold in either layer must refuse dispatch at
        both gates; ``self.held_gates`` keeps what they returned.
        Returns the result, the statuses read and the quota entry.
        """
        if prior_observed is not None:
            self.observe('CLAUDE_QUOTA_EXHAUSTED', prior_observed)
        real_read = self.store.get_worker_observations
        real_write = self.store.record_worker_observation
        reads, injecting, checking, auth_writes, paused = [], [], [], [], []
        self.held_gates = []

        def gates_after_commit():
            checking.append(True)
            try:
                if waq.view_auth_held(real_read(), WORKER, wa.QUOTA_LAYER):
                    self.held_gates.append(self.refusals())
            finally:
                checking.clear()

        def write(**fields):
            if injecting and fields['layer'] in (wa.QUOTA_LAYER, waq.AUTH_HOLD_LAYER):
                auth_writes.append(fields['layer'])
                if pause_auth and len(auth_writes) == 2:
                    paused.append(fields)  # the auth refusal pauses here
                    return None
            result = real_write(**fields)
            gates_after_commit()
            return result

        def read():
            view = real_read()
            if injecting or checking:
                return view  # a read of the injected auth record or a gate check
            reads.append(view[WORKER][wa.QUOTA_LAYER]['status'])
            if len(reads) == 1:
                injecting.append(True)
                try:
                    self.assertEqual(self.observe(AUTH, self.now), wa.QUOTA_EXHAUSTED)
                finally:
                    injecting.clear()
            return view

        record = {'task_id': '5' * 32, 'state': 'PM_RESPONDED',
                  'developer': self.ordinary_developer(quota_fail)}
        with mock.patch.object(self.store, 'get_worker_observations', side_effect=read), \
                mock.patch.object(self.store, 'record_worker_observation',
                                  side_effect=write):
            result = wa.observe(self.store, record, now=self.now + timedelta(seconds=1))
            # The auth refusal commits its marker before its quota copy.
            self.assertEqual(auth_writes, [waq.AUTH_HOLD_LAYER, wa.QUOTA_LAYER])
            if pause_auth:
                self.assertEqual(len(paused), 1)
                checking.append(True)
                try:
                    self.paused_state = (waq.live_auth_hold(self.store, WORKER),
                                         wa.fresh_quota_fail(self.store, WORKER),
                                         self.refusals(), self.quota())
                finally:
                    checking.clear()
                write(**paused.pop())  # the auth refusal resumes
        return result, reads, self.quota()

    def assert_auth_hold(self, entry, observed):
        self.assertEqual(entry['evidence_sha256'], waq.auth_hold_digest(WORKER))
        self.assertEqual(entry['observed_at'], wa._stamp(observed))
        self.assertEqual(entry['fresh_until'], wa._stamp(observed + wa.MAX_RESET_WINDOW))
        self.assertEqual(self.refusals(), (wa.REFUSAL_CODE, wa.REFUSAL_CODE))

    def assert_gates_held_after_every_commit(self):
        # From the auth refusal's first commit on, no gate read was ever open.
        self.assertTrue(self.held_gates)
        self.assertEqual(set(self.held_gates), {(wa.REFUSAL_CODE, wa.REFUSAL_CODE)})

    def test_an_auth_refusal_between_the_check_and_the_write_is_kept(self):
        # The prior entry is fresh: the guarded write expects its FAIL.
        result, reads, held = self.race_ordinary_pass(self.now - timedelta(minutes=5))
        self.assertEqual(result, wa.AVAILABLE)
        # The stale check read FAIL; the refused write read again and saw the hold.
        self.assertEqual(reads, ['FAIL', 'FAIL'])
        self.assertEqual(held['status'], 'FAIL')
        self.assert_auth_hold(held, self.now)
        self.assert_gates_held_after_every_commit()

    def test_an_auth_refusal_raced_over_an_aged_out_entry_is_kept(self):
        # The prior entry has aged out (the view reads UNKNOWN): every stored
        # status is tried against it and each is refused once the hold is in.
        result, reads, held = self.race_ordinary_pass(self.now - timedelta(minutes=40))
        self.assertEqual(result, wa.AVAILABLE)
        self.assertEqual(reads, ['UNKNOWN', 'FAIL'])
        self.assert_auth_hold(held, self.now)
        self.assert_gates_held_after_every_commit()

    def test_an_auth_refusal_raced_into_an_empty_store_is_kept(self):
        # v91 F1: no quota observation exists, so the store cannot guard the
        # ordinary write. The marker, committed first, holds, and the raced
        # quota copy is put back by a write guarded by the ordinary write.
        for quota_fail, status, result in ((False, 'PASS', wa.AVAILABLE),
                                           (True, 'FAIL', wa.QUOTA_EXHAUSTED)):
            with self.subTest(quota_fail=quota_fail):
                self.new_store()
                outcome, reads, held = self.race_ordinary_pass(None, quota_fail=quota_fail)
                self.assertEqual(outcome, result)
                # The check read absence; the read after the write saw its own write.
                self.assertEqual(reads, ['UNKNOWN', status])
                self.assertEqual(held['status'], 'FAIL')
                self.assert_auth_hold(held, self.now)
                self.assert_auth_hold(self.marker(), self.now)
                self.assertTrue(waq.live_auth_hold(self.store, WORKER))
                self.assert_gates_held_after_every_commit()

    def test_an_ordinary_write_between_the_two_auth_writes_never_opens_the_gate(self):
        # v92 F1: the ordinary observation read an empty store; the auth
        # refusal then commits its first write and pauses before its second;
        # the ordinary observation runs to its end from its empty snapshot.
        for quota_fail, status, result in ((False, 'PASS', wa.AVAILABLE),
                                           (True, 'FAIL', wa.QUOTA_EXHAUSTED)):
            for copy_back in (True, False):
                with self.subTest(quota_fail=quota_fail, copy_back=copy_back):
                    self.new_store()
                    with mock.patch.object(
                            waq, 'raced_hold_copy',
                            wraps=waq.raced_hold_copy if copy_back else
                            (lambda *_args: None)):
                        outcome, reads, held = self.race_ordinary_pass(
                            None, quota_fail=quota_fail, pause_auth=True)
                    self.assertEqual(outcome, result)
                    self.assertEqual(reads, ['UNKNOWN', status])
                    # Before the auth refusal resumed: held at both gates.
                    live, fresh, refusals, paused_quota = self.paused_state
                    self.assertTrue(live)
                    self.assertTrue(fresh)
                    self.assertEqual(refusals, (wa.REFUSAL_CODE, wa.REFUSAL_CODE))
                    if copy_back:
                        # The ordinary write's quota entry was turned into the hold.
                        self.assertEqual(paused_quota['status'], 'FAIL')
                        self.assertEqual(paused_quota['evidence_sha256'],
                                         waq.auth_hold_digest(WORKER))
                        self.assertEqual(paused_quota['observed_at'], wa._stamp(self.now))
                    else:
                        self.assertEqual(paused_quota['status'], status)
                    self.assert_gates_held_after_every_commit()
                    # After it resumed: both layers hold until a recovery.
                    self.assert_auth_hold(held, self.now)
                    self.assert_auth_hold(self.marker(), self.now)

    def test_the_marker_alone_holds_when_the_quota_copy_is_lost(self):
        # v91 F1: even if the copy back never happens, the raced ordinary
        # observation never reopens dispatch; only the recovery does.
        for quota_fail in (False, True):
            with self.subTest(quota_fail=quota_fail):
                self.new_store()
                with mock.patch.object(waq, 'raced_hold_copy', return_value=None):
                    self.race_ordinary_pass(None, quota_fail=quota_fail)
                entry = self.quota()
                self.assertNotEqual(entry['evidence_sha256'], waq.auth_hold_digest(WORKER))
                self.assertEqual(entry['source'], 'LOCAL_OBSERVATION')
                self.assert_auth_hold(self.marker(), self.now)
                self.assertTrue(waq.live_auth_hold(self.store, WORKER))
                self.assertTrue(wa.fresh_quota_fail(self.store, WORKER))
                # Later ordinary observations write nothing while the marker holds.
                self.observe_ordinary(self.now + timedelta(seconds=5))
                self.assertEqual(self.quota(), entry)
                self.assertEqual(self.refusals(), (wa.REFUSAL_CODE, wa.REFUSAL_CODE))
                # The existing recovery command releases it, marker included.
                github_get = mock.Mock(return_value=_comment(
                    wa._stamp(self.now + timedelta(seconds=20))))
                result = wa.record_owner_recovery(
                    self.store, WORKER, RELAY_URL,
                    now=self.now + timedelta(seconds=30), github_get=github_get)
                self.assertEqual(result['after']['status'], 'PASS')
                self.assertEqual(self.marker()['status'], 'PASS')
                self.assertFalse(waq.live_auth_hold(self.store, WORKER))
                self.assertEqual(self.refusals(), (None, None))

    def test_a_recovery_older_than_the_marker_is_stale(self):
        # The recovery comment must follow the auth refusal the marker holds.
        with mock.patch.object(waq, 'raced_hold_copy', return_value=None):
            self.race_ordinary_pass(None)
        github_get = mock.Mock(return_value=_comment(
            wa._stamp(self.now - timedelta(seconds=30))))
        with self.assertRaises(LLMToolError) as raised:
            wa.record_owner_recovery(self.store, WORKER, RELAY_URL,
                                     now=self.now + timedelta(seconds=30),
                                     github_get=github_get)
        self.assertEqual(str(raised.exception), 'WORKER_QUOTA_RECOVERY_STALE')
        self.assertTrue(waq.live_auth_hold(self.store, WORKER))
        self.assertEqual(self.refusals(), (wa.REFUSAL_CODE, wa.REFUSAL_CODE))

    def test_the_hold_freshness_stays_within_the_store_maximum_age(self):
        self.observe(AUTH, self.now)
        entry = self.quota()
        stored = (datetime.strptime(entry['fresh_until'], '%Y-%m-%dT%H:%M:%SZ') -
                  datetime.strptime(entry['observed_at'], '%Y-%m-%dT%H:%M:%SZ'))
        self.assertLessEqual(stored, timedelta(days=task_store.WORKER_AVAILABILITY_MAX_AGE_DAYS))
        self.assertEqual(stored, wa.MAX_RESET_WINDOW)

    def test_an_aged_out_auth_hold_still_blocks_until_recovery(self):
        # v93 F2: the stored observation ages out; the gate stays closed.
        observed = self.now - wa.MAX_RESET_WINDOW - timedelta(days=1)
        self.assertEqual(self.observe(AUTH, observed), wa.QUOTA_EXHAUSTED)
        held = self.quota()
        self.assertEqual(held['status'], 'UNKNOWN')  # the store view aged it out
        self.assertTrue(waq.live_auth_hold(self.store, WORKER))
        self.assertTrue(wa.fresh_quota_fail(self.store, WORKER))
        self.assertEqual(self.refusals(), (wa.REFUSAL_CODE, wa.REFUSAL_CODE))
        # Ordinary observations still never replace it.
        self.assertEqual(self.observe_ordinary(self.now),
                         [wa.AVAILABLE, wa.QUOTA_EXHAUSTED])
        self.assertEqual(self.quota(), held)
        self.assertEqual(self.refusals(), (wa.REFUSAL_CODE, wa.REFUSAL_CODE))
        # The existing recovery command releases it.
        github_get = mock.Mock(return_value=_comment(
            wa._stamp(self.now - timedelta(minutes=2))))
        result = wa.record_owner_recovery(self.store, WORKER, RELAY_URL, now=self.now,
                                          github_get=github_get)
        self.assertEqual(result['after']['status'], 'PASS')
        self.assertEqual(self.quota()['source'], 'AUTHORIZED_OPERATION')
        self.assertFalse(waq.live_auth_hold(self.store, WORKER))
        self.assertEqual(self.refusals(), (None, None))

    def test_an_aged_out_ordinary_quota_stop_is_not_recoverable_as_a_hold(self):
        # Only an auth hold is read as held after ageing out.
        self.observe('CLAUDE_QUOTA_EXHAUSTED', self.now - timedelta(minutes=40))
        github_get = mock.Mock(return_value=_comment(
            wa._stamp(self.now - timedelta(minutes=2))))
        with self.assertRaises(LLMToolError) as raised:
            wa.record_owner_recovery(self.store, WORKER, RELAY_URL, now=self.now,
                                     github_get=github_get)
        self.assertEqual(str(raised.exception), 'WORKER_QUOTA_RECOVERY_NO_FAIL')
        github_get.assert_not_called()

    def test_quota_stop_expires_and_is_held_as_before(self):
        # 40 minutes ago: past FRESH_FOR, reads UNKNOWN and does not refuse.
        self.observe('CLAUDE_QUOTA_EXHAUSTED', self.now - timedelta(minutes=40))
        self.assertEqual(self.quota()['status'], 'UNKNOWN')
        self.assertEqual(self.refusals(), (None, None))
        # Now: held for FRESH_FOR only.
        self.assertEqual(self.observe('CLAUDE_QUOTA_EXHAUSTED', self.now),
                         wa.QUOTA_EXHAUSTED)
        self.assertEqual(self.quota()['fresh_until'], wa._stamp(self.now + wa.FRESH_FOR))
        self.assertEqual(self.refusals(), (wa.REFUSAL_CODE, wa.REFUSAL_CODE))

    def test_status_failure_never_blocks_dispatch(self):
        self.assertIsNone(self.observe('CLAUDE_STATUS_FAILED', self.now))
        self.assertEqual(self.quota()['status'], 'UNKNOWN')
        self.assertEqual(self.refusals(), (None, None))

    def test_the_auth_code_is_classified_on_the_claude_route_only(self):
        for profile in ('agy', 'opencode', 'gw-agent', 'codex'):
            with self.subTest(profile=profile):
                record = {'task_id': TASK, 'developer': _developer(
                    AUTH, provider_profile=profile)}
                self.assertIsNone(wa.classify(record))


def load_tests(loader, tests, pattern):
    # Run only this module's own tests, not the inherited evidence tests.
    suite = unittest.TestSuite()
    for case in (RouteAuthDecisionTests, AuthHoldGateTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    for name in loader.getTestCaseNames(AuthRefusalRecordTests):
        if name in AuthRefusalRecordTests.__dict__:
            suite.addTest(AuthRefusalRecordTests(name))
    return suite


if __name__ == '__main__':
    unittest.main()
