"""#1019: the PM inbox reports idle Developer routes as a reminder.

Idle notes and the reminder limit are covered by test_idle_route_notes.

Offline only: a real isolated TaskStore, record-pm Tasks and assignment and
availability sidecars. The dispatch policy is replaced by a per-test table, and
the D6 registration by a fixed value. Synthetic test data only; no
credential-shaped strings are used.
"""

import json
import os
import tempfile
import unittest
import uuid
from argparse import Namespace
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import active_pm_inbox, developer_assignment_inbox, idle_route_notes
from llmtool import idle_route_reminder, pinned_scan_once, remote_test, task_advance
from llmtool import task_store as task_store_module
from llmtool import task_submission_cli, trust, worker_availability, worker_dispatch
from llmtool.errors import LLMToolError
from llmtool.store_fingerprint import fingerprint_directory
from llmtool.task_store import TaskStore
from llmtool.worker_dispatch import PolicyDecision
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


ROUTES = ['agy', 'claude-developer', 'codex-developer', 'company-gw', 'gw-agent',
          'opencode-developer']
STORE_CODE = 'IDLE_ROUTES_STORE_UNREADABLE'
POLICY_CODE = 'IDLE_ROUTES_POLICY_UNREADABLE'
INBOX_KEYS = {'pm_session_id', 'status', 'events', 'blocked', 'unreadable_task_count',
              'unclaimed_assignments', 'claimed_assignments', 'developer_routes'}
# provider_profile -> (dispatch route, session semantics, running provider type)
PROFILES = {
    'agy': ('agy', 'CLI_REPORTED_SESSION_ID', 'agy-cli'),
    'claude': ('claude-developer', 'NO_NATIVE_SESSION_ID_EXPOSED', None),
    'codex': ('codex-developer', 'NO_NATIVE_SESSION_ID_EXPOSED', 'codex-cli'),
    'company-gw': ('company-gw', 'NO_NATIVE_SESSION_ID_EXPOSED', 'openai-compatible'),
    'gw-agent': ('gw-agent', 'CLI_REPORTED_SESSION_ID', 'gw-agent-cli'),
    'opencode': ('opencode-developer', 'CLI_REPORTED_SESSION_ID', 'opencode-cli'),
}
_RESPONSE = json.dumps({
    'schema_version': 1,
    'summary': 'Synthetic PM plan.',
    'developer_assignment': {
        'route': 'agy', 'risk': 'LOW', 'goal': 'Synthetic idle route test.',
        'acceptance': ['reminder works'],
    },
})


def _stamp(value):
    return value.strftime('%Y-%m-%dT%H:%M:%SZ')


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _without(*routes):
    return [route for route in ROUTES if route not in routes]


class _Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(os.path.realpath(temp.name))
        self.pm_cwd = self.base / 'pm-root'
        self.pm_cwd.mkdir()
        env = patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.base / 'claude-config'),
                                      'HOME': str(self.base / 'home')})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)
        # Route -> refusal code; a route that is not listed is ALLOWED.
        self.policy = {}
        gate = patch('llmtool.worker_dispatch.evaluate', side_effect=self._evaluate)
        self.gate = gate.start()
        self.addCleanup(gate.stop)
        self.session = self._claude_session()
        self.key = 'pm-' + self.session
        self.other_session = self._claude_session()
        state = self.base / 'state'
        state.mkdir(mode=0o700)
        os.chmod(state, 0o700)
        self.store = TaskStore(state / 'tasks')
        self.store._ensure_root()

    def _evaluate(self, worker_key, owner_assignment_ref=None, task_id=None):
        reason = self.policy.get(worker_key, 'OWNER_POLICY_ALLOWED')
        return PolicyDecision(worker_key, reason == 'OWNER_POLICY_ALLOWED', reason, 'a' * 64)

    def _claude_session(self):
        native = str(uuid.uuid4())
        path = active_pm_inbox.claude_session_file(native, str(self.pm_cwd))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{}\n', encoding='utf-8')
        return native

    def _record_pm(self, session=None):
        out = StringIO()
        with redirect_stdout(out):
            code = task_submission_cli.run_task_record_pm(
                Namespace(stdin_json=True,
                          pm_session_id=self.session if session is None else session,
                          pm_runtime=None, pm_cwd=str(self.pm_cwd)),
                store=self.store,
                input_stream=StringIO(json.dumps({'request': 'Synthetic idle route test.',
                                                  'response': _RESPONSE})))
        self.assertEqual(code, 0)
        return json.loads(out.getvalue())['task_id']

    def _developer(self, profile):
        developer = {
            'assignment_id': uuid.uuid4().hex, 'selection_source': 'USER',
            'state': 'DEVELOPER_PENDING', 'provider_profile': profile,
            'provider_type': None, 'model': None,
            'backend_session_semantics': PROFILES[profile][1],
            'session_id': 'dev-synthetic', 'source_sha': 'a' * 40,
            'source_sha_binding': 'UNVERIFIED_CALLER_INPUT', 'read_paths': ['a.py'],
            'write_paths': ['a.py'], 'acceptance': ['synthetic acceptance'],
            'context_sha256': 'b' * 64, 'egress_basis': 'Synthetic test data.',
            'input_bytes': 1, 'max_tokens': None, 'artifact_format': 'unified_diff',
            'artifact': None, 'artifact_sha256': None, 'usage': None, 'error_code': None,
            'created_at': _stamp(_now()), 'timeout_seconds': 3600,
        }
        if profile in ('agy', 'claude'):
            developer['owner_assignment_ref'] = None
        if profile == 'opencode':
            developer['execution'] = None
        return developer

    def _write_developer(self, task_id, developer):
        # Dispatch policy is covered elsewhere; this only stores a Developer block.
        with patch.object(worker_dispatch, 'authorize_task_store_change', return_value=None):
            self.store.update(task_id, developer=developer)

    def _pending_task(self, profile, *, session=None):
        task_id = self._record_pm(session)
        developer = self._developer(profile)
        self._write_developer(task_id, developer)
        return task_id, developer

    def _dispatch(self, task_id, developer):
        running = dict(developer, state='DEVELOPER_DISPATCHING',
                       provider_type=PROFILES[developer['provider_profile']][2],
                       model='gw' if developer['provider_profile'] == 'gw-agent'
                       else 'synthetic-model')
        self._write_developer(task_id, running)
        return running

    def _end(self, task_id, developer, error_code='CODEX_UNAVAILABLE'):
        self._write_developer(task_id, dict(
            developer, state='DEVELOPER_UNAVAILABLE', error_code=error_code))

    def _raw_record(self, developer):
        task_id = uuid.uuid4().hex
        path = self.store.root / (task_id + '.json')
        path.write_text(json.dumps({'task_id': task_id, 'developer': developer}),
                        encoding='utf-8')
        os.chmod(path, 0o600)
        return path

    def _assign(self, worker, d6_task_id, *, now=None):
        registration = SimpleNamespace(root=str(self.base / 'worktree'),
                                       result_sha='1' * 40)
        with patch.object(developer_assignment_inbox, '_registration',
                          return_value=registration):
            return developer_assignment_inbox.assign(
                self.store, worker=worker, d6_task_id=d6_task_id,
                common_dir=str(self.base / 'repo' / '.git'),
                pm_session_key='pm-' + self.other_session, expires_in=600, now=now)

    def _observation(self, worker, layer, status, *, observed=None, fresh_for=1800, **extra):
        observed = _now() if observed is None else observed
        self.store.record_worker_observation(
            worker_key=worker, layer=layer, status=status, observed_at=_stamp(observed),
            fresh_until=_stamp(observed + timedelta(seconds=fresh_for)),
            source='TEST_FIXTURE', evidence_sha256='c' * 64, **extra)

    def _view(self):
        return idle_route_reminder.observe(self.store)

    def _read(self):
        return active_pm_inbox.read_inbox(self.store, self.key)


class IdleConditionTests(_Case):
    def test_every_allowed_route_of_an_empty_store_is_idle(self):
        self.assertEqual(list(idle_route_reminder.DEVELOPER_ROUTES), ROUTES)
        inbox = self._read()
        self.assertEqual(set(inbox), INBOX_KEYS)
        self.assertEqual(inbox['developer_routes'],
                         {'idle': ROUTES, 'excused': [], 'unknown': []})
        self.assertEqual(inbox['status'], 'OK')

    def test_peek_does_not_report_routes(self):
        self.assertNotIn('developer_routes',
                         active_pm_inbox.peek_inbox(self.store, self.key))

    def test_only_an_allowed_route_is_idle_and_policy_is_read_each_time(self):
        self.policy = {'codex-developer': 'OWNER_PAUSED',
                       'agy': 'OWNER_ASSIGNMENT_REQUIRED'}
        self.assertEqual(self._view(), {'idle': _without('agy', 'codex-developer'),
                                        'excused': [], 'unknown': []})
        self.policy = {'claude-developer': 'OWNER_PAUSED'}
        self.assertEqual(self._view()['idle'], _without('claude-developer'))

    def test_a_run_of_any_pm_session_holds_its_route_for_every_profile(self):
        for profile, (route, _semantics, _provider_type) in PROFILES.items():
            with self.subTest(profile=profile):
                task_id, developer = self._pending_task(profile, session=self.other_session)
                self.assertEqual(self._read()['developer_routes'], {
                    'idle': _without(route),
                    'busy': [{'worker': route, 'reason': 'RUNNING',
                              'task_ids': [task_id]}],
                    'excused': [], 'unknown': []})
                self.store.abandon(task_id, pm_session_id='pm-' + self.other_session,
                                   reason='Synthetic abandonment')
                # An abandoned Task holds no run.
                self.assertEqual(self._view()['idle'], ROUTES)

    def test_dispatching_run_holds_the_route_until_it_ends(self):
        task_id, developer = self._pending_task('codex')
        running = self._dispatch(task_id, developer)
        inbox = self._read()
        self.assertEqual(inbox['developer_routes']['idle'], _without('codex-developer'))
        self.assertEqual(inbox['status'], 'OK')
        self._end(task_id, running)
        self.assertEqual(self._read()['developer_routes']['idle'], ROUTES)

    def test_unknown_outcome_holds_the_route_until_cleanup_is_confirmed(self):
        outcome = {'provider_profile': 'codex', 'state': 'DEVELOPER_OUTCOME_UNKNOWN'}
        for extra, idle in (
                ({}, _without('codex-developer')),
                ({'execution': {'cleanup_status': 'UNKNOWN'}}, _without('codex-developer')),
                ({'execution': {'cleanup_status': 'CONFIRMED'}}, ROUTES)):
            with self.subTest(extra=extra):
                path = self._raw_record(dict(outcome, **extra))
                self.assertEqual(self._view()['idle'], idle)
                path.unlink()

    def test_finished_states_hold_nothing(self):
        for state in ('DEVELOPER_RESPONDED', 'DEVELOPER_UNAVAILABLE',
                      'DEVELOPER_OUTPUT_REJECTED', 'BLOCKED'):
            self._raw_record({'provider_profile': 'agy', 'state': state})
        self.assertEqual(self._view()['idle'], ROUTES)

    def test_a_retired_profile_alias_holds_the_current_route(self):
        self._raw_record({'provider_profile': 'company-gw-agent',
                          'state': 'DEVELOPER_PENDING',
                          'created_at': _stamp(_now()), 'timeout_seconds': 3600})
        self.assertEqual(self._view()['idle'], _without('gw-agent'))

    def test_only_a_live_assignment_holds_its_route(self):
        live = self._assign('claude-developer', 'synthetic-d6-open')
        self._assign('codex-developer', 'synthetic-d6-expired',
                     now=_now() - timedelta(seconds=700))
        claimed = self._assign('agy', 'synthetic-d6-claimed')
        entry = {'decision': 'ALLOWED', 'reason_code': 'OWNER_POLICY_ALLOWED',
                 'policy_sha256': 'a' * 64}
        self.store.claim_developer_assignment(
            claimed['assignment_id'], worker='agy', d6_task_id='synthetic-d6-claimed',
            session_id=str(uuid.uuid4()), account_dir_label='0' * 16,
            clock=lambda: _stamp(_now()), gate=lambda item: (entry, None))
        self.assertEqual(live['state'], 'ASSIGNED')
        self.assertEqual(self._view(), {
            'idle': _without('claude-developer'),
            'busy': [{'worker': 'claude-developer', 'reason': 'ASSIGNED',
                      'task_ids': []}],
            'excused': [], 'unknown': []})


class ExcusedRouteTests(_Case):
    def test_quota_failure_and_route_pause_are_excused_with_their_codes(self):
        self._observation('claude-developer', 'quota', 'FAIL')
        self._observation('agy', 'runtime', 'FAIL', route_failure_count=3,
                          route_paused=True)
        inbox = self._read()
        self.assertEqual(inbox['developer_routes'], {
            'idle': _without('agy', 'claude-developer'),
            'excused': [{'worker': 'agy', 'code': 'WORKER_ROUTE_PAUSED'},
                        {'worker': 'claude-developer',
                         'code': 'WORKER_QUOTA_UNAVAILABLE'}],
            'unknown': []})
        self.assertEqual(inbox['status'], 'OK')

    def test_an_expired_quota_failure_is_not_live(self):
        self._observation('claude-developer', 'quota', 'FAIL',
                          observed=_now() - timedelta(hours=2), fresh_for=3600)
        self.assertEqual(self._view()['idle'], ROUTES)

    def test_a_gw_agent_hold_is_excused(self):
        worker_availability.record_gw_agent_failure(self.store, 'infrastructure')
        view = self._view()
        self.assertEqual(view['idle'], _without('gw-agent'))
        self.assertEqual(view['excused'], [
            {'worker': 'gw-agent', 'code': 'WORKER_GW_AGENT_UNAVAILABLE'}])

    def test_an_unrecorded_gw_agent_hold_is_excused_from_the_task_record(self):
        task_id, developer = self._pending_task('gw-agent')
        running = self._dispatch(task_id, developer)
        self._end(task_id, running, 'DEVELOPER_GW_AGENT_TIMEOUT')
        self.assertEqual(self._view()['excused'], [
            {'worker': 'gw-agent', 'code': 'WORKER_GW_AGENT_HOLD_UNRECORDED'}])

    def test_a_busy_or_not_allowed_route_is_not_listed_as_excused(self):
        task_id, _developer = self._pending_task('codex')
        self._observation('codex-developer', 'quota', 'FAIL')
        self._observation('claude-developer', 'quota', 'FAIL')
        self.policy = {'claude-developer': 'OWNER_PAUSED'}
        self.assertEqual(self._view(), {
            'idle': _without('claude-developer', 'codex-developer'),
            'busy': [{'worker': 'codex-developer', 'reason': 'RUNNING',
                      'task_ids': [task_id]}],
            'excused': [], 'unknown': []})


class ReadOnlyTests(_Case):
    def _files(self):
        return {path.name: (path.read_bytes(), path.stat().st_mtime_ns,
                            path.stat().st_ctime_ns)
                for path in self.store.root.iterdir()}

    def test_read_writes_only_the_reminder_file_and_a_quiet_wait_writes_nothing(self):
        task_id, developer = self._pending_task('codex')
        self._assign('claude-developer', 'synthetic-d6-open')
        self._observation('agy', 'quota', 'FAIL')
        original = self._files()
        forbidden = AssertionError('the reminder never writes this')
        names = ('_write', 'record_completion_event', 'consume_completion_event',
                 'ack_completion_event', 'record_worker_observation')
        patches = [patch.object(TaskStore, name, side_effect=forbidden) for name in names]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self._view()
        self.assertEqual(self._files(), original)
        first = self._read()
        before = self._files()
        added = {idle_route_notes.NOTES_NAME, idle_route_notes.NOTES_LOCK_NAME}
        self.assertEqual(set(before) - set(original), added)
        self.assertEqual({name: before[name] for name in original}, original)
        fingerprint = fingerprint_directory(self.store.root)
        item = patch.object(TaskStore, '_write_sidecar_at', side_effect=forbidden)
        item.start()
        self.addCleanup(item.stop)
        ticks = iter([0.0, 2.0, 4.0])
        second = active_pm_inbox.wait_inbox(
            self.store, self.key, wait=True, timeout=4, clock=lambda: next(ticks),
            sleep=lambda _seconds: None)
        self.assertEqual(first['events'], [])
        self.assertEqual(second['developer_routes'], first['developer_routes'])
        self.assertEqual(self._files(), before)
        self.assertEqual(fingerprint_directory(self.store.root), fingerprint)
        self.assertNotIn('completion_events', self.store.get(task_id))

    def test_an_absent_store_is_not_created(self):
        store = TaskStore(self.base / 'absent' / 'tasks')
        self.assertEqual(idle_route_reminder.observe(store)['idle'], ROUTES)
        self.assertFalse((self.base / 'absent').exists())

    def test_unchanged_records_are_not_parsed_again(self):
        self._pending_task('codex')
        self._record_pm()
        calls = []
        original = self.store._read_at

        def counting(directory, task_id, **options):
            calls.append(task_id)
            return original(directory, task_id, **options)

        with patch.object(self.store, '_read_at', side_effect=counting):
            first = self._view()
            self.assertEqual(len(calls), 2)
            self.assertEqual(self._view(), first)
        self.assertEqual(len(calls), 2)


class WaitWakeTests(_Case):
    def _wait(self, *steps, timeout=12):
        """Run a wait on a fake clock, applying one step during each sleep."""
        now = [0.0]
        pending = list(steps)
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += 2.0
            if pending:
                pending.pop(0)()

        result = active_pm_inbox.wait_inbox(
            self.store, self.key, wait=True, timeout=timeout, poll=2.0,
            clock=lambda: now[0], sleep=sleep)
        return result, len(sleeps)

    def test_routes_idle_at_the_start_wake_the_wait_at_once(self):
        result, sleeps = self._wait()
        self.assertIs(result['timed_out'], False)
        self.assertEqual(sleeps, 0)
        self.assertEqual(result['developer_routes']['idle'], ROUTES)

    def test_wake_when_a_run_ends(self):
        # Another PM's Task: this PM gets no terminal event, only the reminder.
        task_id, developer = self._pending_task('codex', session=self.other_session)
        running = self._dispatch(task_id, developer)
        self._read()  # reminds the routes that are idle now
        result, sleeps = self._wait(lambda: self._end(task_id, running))
        self.assertIs(result['timed_out'], False)
        self.assertEqual(sleeps, 1)
        self.assertEqual(result['events'], [])
        self.assertIn('codex-developer', result['developer_routes']['idle'])

    def test_a_route_idle_again_within_the_reminder_limit_does_not_wake(self):
        # Another PM's Task: this PM gets no terminal event, only the reminder.
        task_id = self._record_pm(self.other_session)
        developer = self._developer('codex')
        self._read()
        result, sleeps = self._wait(
            lambda: self._write_developer(task_id, developer),
            lambda: self._end(task_id, self._dispatch(task_id, developer)))
        self.assertIs(result['timed_out'], True)
        self.assertEqual(sleeps, 6)
        self.assertIn('codex-developer', result['developer_routes']['idle'])

    def test_wake_when_the_policy_allows_a_route_in_an_unchanged_store(self):
        self.policy = {'claude-developer': 'OWNER_PAUSED'}
        self._read()
        result, sleeps = self._wait(self.policy.clear)
        self.assertIs(result['timed_out'], False)
        self.assertEqual(sleeps, 1)
        self.assertEqual(result['developer_routes']['idle'], ROUTES)

    def test_wake_when_a_quota_failure_expires_in_an_unchanged_store(self):
        self._observation('claude-developer', 'quota', 'FAIL')
        self._read()
        expired = []
        original = self.store.get_worker_observations

        def observations():
            view = original()
            if expired:
                view['claude-developer']['quota']['status'] = 'UNKNOWN'
            return view

        with patch.object(self.store, 'get_worker_observations', side_effect=observations):
            result, sleeps = self._wait(lambda: expired.append(True))
        self.assertIs(result['timed_out'], False)
        self.assertEqual(sleeps, 1)
        self.assertEqual(result['developer_routes']['excused'], [])

    def test_a_route_that_stops_being_idle_does_not_wake_and_is_reported(self):
        self._read()
        result, _sleeps = self._wait(
            lambda: self.policy.update({'claude-developer': 'OWNER_PAUSED'}))
        self.assertIs(result['timed_out'], True)
        self.assertEqual(result['developer_routes']['idle'], _without('claude-developer'))

    def test_a_newly_excused_route_does_not_wake(self):
        self._read()
        result, _sleeps = self._wait(
            lambda: self._observation('claude-developer', 'quota', 'FAIL'))
        self.assertIs(result['timed_out'], True)
        self.assertEqual([item['worker'] for item in result['developer_routes']['excused']],
                         ['claude-developer'])

    def test_policy_doubt_never_wakes_the_wait(self):
        broken = {route: 'WORKER_POLICY_INVALID' for route in ROUTES}
        self._read()
        for start, steps in (
                (broken, (self.policy.clear,)),
                ({}, (lambda: self.policy.update(broken), self.policy.clear))):
            with self.subTest(start=bool(start)):
                self.policy.clear()
                self.policy.update(start)
                result, _sleeps = self._wait(*steps)
                self.assertIs(result['timed_out'], True)
                self.assertEqual(result['status'], 'OK')
                self.assertEqual(result['developer_routes']['idle'], ROUTES)

    def test_a_policy_that_stays_unreadable_is_reported_at_the_timeout(self):
        self._read()
        result, _sleeps = self._wait(lambda: self.policy.update(
            {route: 'WORKER_POLICY_MISSING' for route in ROUTES}))
        self.assertIs(result['timed_out'], True)
        self.assertEqual(result['status'], 'ATTENTION')
        self.assertEqual(result['developer_routes']['error_code'], POLICY_CODE)

    def test_store_doubt_never_wakes_the_wait(self):
        path = self.store.root / (self._record_pm(self.other_session) + '.json')
        self._read()
        os.chmod(path, 0o644)
        result, _sleeps = self._wait(lambda: os.chmod(path, 0o600))
        self.assertIs(result['timed_out'], True)
        self.assertEqual(result['status'], 'OK')
        self.assertEqual(result['developer_routes']['idle'], ROUTES)


class ConcurrentChangeTests(_Case):
    """A record that changes during a scan is read again or leaves the routes unknown."""

    _RUNNING = {'provider_profile': 'codex', 'state': 'DEVELOPER_PENDING',
                'created_at': _stamp(_now()), 'timeout_seconds': 3600}
    _FINISHED = {'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED'}

    def _replace_record(self, path, developer):
        # Replaced atomically, as the store writes a record.
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps({'task_id': path.stem, 'developer': developer}),
                             encoding='utf-8')
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)

    def _after_each_read(self, action):
        """Run ``action(task_id)`` between a record's read and the scan's next step."""
        reads = []
        original = idle_route_reminder._summarize

        def summarize(record):
            summary = original(record)
            reads.append(record['task_id'])
            action(record['task_id'])
            return summary

        item = patch.object(idle_route_reminder, '_summarize', side_effect=summarize)
        item.start()
        self.addCleanup(item.stop)
        return reads

    def test_a_record_replaced_after_its_read_is_read_again(self):
        path = self._raw_record(self._FINISHED)
        pending = [self._RUNNING]

        def replace(_task_id):
            if pending:
                self._replace_record(path, pending.pop())

        reads = self._after_each_read(replace)
        self.assertEqual(self._view(), {
            'idle': _without('codex-developer'),
            'busy': [{'worker': 'codex-developer', 'reason': 'RUNNING',
                      'task_ids': [path.stem]}],
            'excused': [], 'unknown': []})
        self.assertEqual(len(reads), 2)

    def test_an_earlier_record_replaced_during_the_scan_is_read_again(self):
        first, second = sorted((self._raw_record(self._FINISHED),
                                self._raw_record(self._FINISHED)))
        pending = [self._RUNNING]

        def replace(task_id):
            if task_id == second.stem and pending:
                self._replace_record(first, pending.pop())

        reads = self._after_each_read(replace)
        self.assertEqual(self._view()['idle'], _without('codex-developer'))
        self.assertEqual(reads, [first.stem, second.stem, first.stem])

    def test_a_task_added_during_the_scan_is_seen(self):
        self._raw_record(self._FINISHED)
        pending = [self._RUNNING]

        def add(_task_id):
            if pending:
                self._raw_record(pending.pop())

        reads = self._after_each_read(add)
        self.assertEqual(self._view()['idle'], _without('codex-developer'))
        self.assertEqual(len(reads), 2)

    def test_records_that_keep_changing_leave_the_routes_unknown(self):
        path = self._raw_record(self._FINISHED)
        states = [self._RUNNING, self._FINISHED]

        def replace(_task_id):
            states.reverse()
            self._replace_record(path, states[0])

        reads = self._after_each_read(replace)
        self.assertEqual(self._view(), {'idle': [], 'excused': [], 'unknown': ROUTES,
                                        'error_code': STORE_CODE})
        self.assertEqual(len(reads), 3)

    def test_a_run_starting_during_the_scan_does_not_wake_the_wait(self):
        # Another PM's Task, so its ended run is no terminal event of this PM.
        first, developer = self._pending_task('codex', session=self.other_session)
        running = self._dispatch(first, developer)
        self._read()  # reminds the routes that are idle now
        starting = {}

        def start(task_id):
            if task_id in starting:
                self._write_developer(task_id, starting.pop(task_id))

        self._after_each_read(start)
        started = {}

        def hand_over():
            # The first run ends while another Task starts one just after its read.
            self._end(first, running)
            started['task_id'] = self._record_pm()
            starting[started['task_id']] = self._developer('codex')

        now = [0.0]
        steps = [hand_over]

        def sleep(_seconds):
            now[0] += 2.0
            if steps:
                steps.pop()()

        result = active_pm_inbox.wait_inbox(
            self.store, self.key, wait=True, timeout=6, poll=2.0,
            clock=lambda: now[0], sleep=sleep)
        self.assertEqual(starting, {})
        self.assertIs(result['timed_out'], True)
        self.assertEqual(result['developer_routes'], {
            'idle': _without('codex-developer'),
            'busy': [{'worker': 'codex-developer', 'reason': 'RUNNING',
                      'task_ids': [started['task_id']]}],
            'excused': [], 'unknown': []})


class FailClosedTests(_Case):
    def assert_store_doubt(self, view, unknown=ROUTES):
        self.assertEqual(view, {'idle': [], 'excused': [], 'unknown': unknown,
                                'error_code': STORE_CODE})

    def test_unreadable_task_of_another_session(self):
        task_id = self._record_pm(self.other_session)
        path = self.store.root / (task_id + '.json')
        os.chmod(path, 0o644)
        self.assert_store_doubt(self._view())
        inbox = self._read()
        self.assertEqual(inbox['status'], 'ATTENTION')
        self.assert_store_doubt(inbox['developer_routes'])
        # #3195: the unreadable Task is shown as needing the PM, not hidden.
        self.assertEqual(inbox['pm_needed'], [
            {'worker': 'unattributed', 'task_ids': [task_id]}])

    def test_a_record_that_cannot_be_judged(self):
        for developer in ('not-an-object',
                          {'provider_profile': 'codex', 'state': 'SYNTHETIC_STATE'},
                          {'provider_profile': 'synthetic', 'state': 'DEVELOPER_PENDING'},
                          {'state': 'DEVELOPER_PENDING'}):
            with self.subTest(developer=developer):
                path = self._raw_record(developer)
                self.assert_store_doubt(self._view())
                path.unlink()

    def test_only_allowed_routes_are_unknown_when_the_policy_is_readable(self):
        self.policy = {'codex-developer': 'OWNER_PAUSED'}
        self._raw_record('not-an-object')
        self.assert_store_doubt(self._view(), _without('codex-developer'))

    def test_damaged_sidecars_give_attention(self):
        self._assign('claude-developer', 'synthetic-d6-open')
        self._observation('agy', 'quota', 'FAIL')
        for name in (task_store_module.WORKER_AVAILABILITY_NAME,
                     task_store_module.ASSIGNMENTS_NAME):
            with self.subTest(name=name):
                path = self.store.root / name
                original = path.read_bytes()
                path.write_bytes(b'{')
                inbox = self._read()
                self.assertEqual(inbox['unreadable_task_count'], 0)
                self.assertEqual(inbox['status'], 'ATTENTION')
                self.assert_store_doubt(inbox['developer_routes'])
                path.write_bytes(original)

    def test_a_store_that_cannot_be_listed(self):
        with patch.object(self.store, 'task_ids',
                          side_effect=LLMToolError('synthetic store failure')):
            self.assert_store_doubt(self._view())

    def _assert_unlisted_inbox(self, inbox):
        self.assertEqual(inbox['status'], 'ATTENTION')
        self.assertEqual(inbox['store_error_code'], 'TASK_STORE_UNAVAILABLE')
        self.assertEqual(inbox['events'], [])
        self.assertEqual(inbox['blocked'], [])
        self.assert_store_doubt(inbox['developer_routes'])

    def _wait_without_sleeping(self, sleep):
        return active_pm_inbox.wait_inbox(
            self.store, self.key, wait=True, timeout=12, poll=2.0,
            clock=lambda: 0.0, sleep=sleep)

    def test_read_and_wait_report_an_unreadable_store_root(self):
        # A root that is not owner-only cannot be opened, so nothing can be listed.
        os.chmod(self.store.root, 0o755)
        self.addCleanup(os.chmod, self.store.root, 0o700)
        inbox = self._read()
        self._assert_unlisted_inbox(inbox)
        self.assertEqual(set(inbox),
                         INBOX_KEYS | {'store_error_code', 'assignments_error_code'})

        def sleep(_seconds):
            raise AssertionError('an unlisted store ends the wait at once')

        waited = self._wait_without_sleeping(sleep)
        self._assert_unlisted_inbox(waited)
        self.assertIs(waited['timed_out'], False)

    def test_a_store_that_becomes_unreadable_ends_the_wait(self):
        self.addCleanup(os.chmod, self.store.root, 0o700)
        self._read()  # reminds the idle routes, so the wait reaches its first sleep
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) > 1:
                raise AssertionError('an unlisted store ends the wait')
            os.chmod(self.store.root, 0o755)

        waited = self._wait_without_sleeping(sleep)
        self.assertEqual(len(sleeps), 1)
        self._assert_unlisted_inbox(waited)
        self.assertIs(waited['timed_out'], False)

    def test_a_failed_listing_leaves_the_routes_unknown_in_the_inbox(self):
        # Only the inbox scan fails; a later listing must not make a route idle.
        original = self.store.task_ids
        failures = [LLMToolError('synthetic store failure')]

        def task_ids():
            if failures:
                raise failures.pop()
            return original()

        with patch.object(self.store, 'task_ids', side_effect=task_ids):
            inbox = self._read()
        self._assert_unlisted_inbox(inbox)

    def test_peek_still_refuses_a_store_that_cannot_be_listed(self):
        with patch.object(self.store, 'task_ids',
                          side_effect=LLMToolError('synthetic store failure')):
            with self.assertRaises(LLMToolError):
                active_pm_inbox.peek_inbox(self.store, self.key)

    def test_unreadable_policy(self):
        for failure in (
                lambda worker_key: PolicyDecision(
                    worker_key, False, 'WORKER_REPOSITORY_CONFIG_INVALID', None),
                LLMToolError('synthetic policy failure')):
            with self.subTest(failure=type(failure).__name__):
                self.gate.side_effect = failure
                inbox = self._read()
                self.assertEqual(inbox['status'], 'ATTENTION')
                self.assertEqual(inbox['developer_routes'], {
                    'idle': [], 'excused': [], 'unknown': ROUTES,
                    'error_code': POLICY_CODE})


    def test_scan_marks_pinned_scan_once_extent(self):
        common_dir = self.base / 'shared-d6.git'
        common_dir.mkdir()
        head = 'd' * 40
        base = 'a' * 40
        for _ in range(2):
            developer = dict(self._developer('agy'), state='DEVELOPER_RESPONDED')
            path = self._raw_record(developer)
            record = json.loads(path.read_text(encoding='utf-8'))
            record['published_pr'] = {'pr': 17, 'head_sha': head}
            record['completion'] = {
                'executor_task_id': 'executor-1',
                'evidence': {'common_dir': str(common_dir)},
            }
            path.write_text(json.dumps(record), encoding='utf-8')

        calls = []

        def search(root, src_base, src_head, *, profile=None):
            calls.append((root, src_base, src_head))
            return ('test_idle_route_reminder',), None

        reg = SimpleNamespace(root=str(self.base / 'wt'),
                              source_sha=base, result_sha=head)
        with patch.object(remote_test, 'read_d6_registration', return_value=reg), \
                patch.object(task_advance, '_pinned_test_modules_for_repo',
                             side_effect=search):
            needed = idle_route_reminder.pm_needed(self.store, rescan=True)
        self.assertIsNotNone(needed)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(pinned_scan_once._ACTIVE_SCAN.get())

        # An error during the scan also clears the extent.
        with patch.object(idle_route_reminder, '_scan_pass',
                          side_effect=RuntimeError('synthetic pass error')):
            self.assertIsNone(idle_route_reminder.pm_needed(self.store, rescan=True))
        self.assertIsNone(pinned_scan_once._ACTIVE_SCAN.get())


class OtherProjectTests(_Case):
    """The Workers are shared: a run of any project holds its route in every view."""

    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {trust.PROJECT_ENV: 'alpha'})
        env.start()
        self.addCleanup(env.stop)
        selected = patch.object(TaskStore, '_selected_trust', staticmethod(
            lambda: None if trust.PROJECT_ENV not in os.environ else SimpleNamespace(
                project_id=os.environ[trust.PROJECT_ENV],
                binding_sha256='1' * 64, sha256='2' * 64)))
        selected.start()
        self.addCleanup(selected.stop)
        self.store.for_command()

    def _put(self, project, state='DEVELOPER_PENDING', *, profile='codex', age=0, **extra):
        path = self._raw_record({
            'provider_profile': profile, 'state': state, 'timeout_seconds': 600,
            'assignment_id': uuid.uuid4().hex,
            'created_at': _stamp(_now() - timedelta(seconds=age)), **extra})
        if project is not None:
            record = json.loads(path.read_text(encoding='utf-8'))
            record.update(project_id=project, trust_binding_sha256='1' * 64,
                          trust_sha256='2' * 64)
            path.write_text(json.dumps(record), encoding='utf-8')
        return path.stem

    def _busy(self, *task_ids):
        return {'idle': _without('codex-developer'),
                'busy': [{'worker': 'codex-developer', 'reason': 'RUNNING',
                          'task_ids': sorted(task_ids)}],
                'excused': [], 'unknown': []}

    def _needed(self):
        return idle_route_reminder.pm_needed(self.store, rescan=True)

    def test_a_pending_run_of_another_project_makes_its_route_busy(self):
        # Selected project alpha sees beta's Task and one that names no project.
        tasks = [self._put('beta'), self._put(None)]
        self.assertEqual(self.store.task_ids(), [])
        self.assertEqual(self._view(), self._busy(*tasks))
        self.assertEqual(self._needed(), {})
        with self.assertRaises(idle_route_notes.IdleNoteRefused) as caught:
            idle_route_notes.record(self.store, route='codex-developer', kind='NO_ELIGIBLE_WORK',
                                    reason='Synthetic reason')
        self.assertEqual(caught.exception.idle_note_code, 'IDLE_NOTE_ROUTE_NOT_IDLE')
        # With no project selected the view is the same.
        del os.environ[trust.PROJECT_ENV]
        self.store.for_command()
        self.assertEqual(self._view(), self._busy(*tasks))

    def test_a_stale_run_of_another_project_is_named_as_stale(self):
        task_id = self._put('beta', age=1201)
        self.assertEqual(self._view(), {
            'idle': _without('codex-developer'), 'excused': [],
            'unknown': ['codex-developer'],
            'stale_runs': [{'worker': 'codex-developer', 'code': 'IDLE_ROUTES_STALE_RUN',
                            'task_ids': [task_id]}]})
        self.assertEqual(self._needed(), {})

    def test_a_finished_run_of_another_project_is_no_news_and_needs_no_pm(self):
        own = self._put('alpha', 'BLOCKED')
        before = idle_route_reminder.observe_runs(self.store)
        self.assertEqual(self._needed(), {'codex-developer': [own]})
        self._put('beta', 'BLOCKED')
        self._put('beta', 'DEVELOPER_UNAVAILABLE', profile='gw-agent',
                  error_code='DEVELOPER_GW_AGENT_TIMEOUT')
        self.assertEqual(idle_route_reminder.observe_runs(self.store), before)
        self.assertEqual(self._needed(), {'codex-developer': [own]})
        # The records read for one project are not reused for the other.
        os.environ[trust.PROJECT_ENV] = 'beta'
        self.store.for_command()
        self.assertNotIn(own, sum(self._needed().values(), []))

    def test_a_record_of_another_project_that_cannot_be_judged_is_doubt(self):
        self._put('beta', 'SYNTHETIC_STATE')
        self.assertEqual(self._view(), {'idle': [], 'excused': [], 'unknown': ROUTES,
                                        'error_code': STORE_CODE})
        self.assertEqual(self._needed(), {})
        with self.assertRaises(idle_route_notes.IdleNoteRefused) as caught:
            idle_route_notes.record(self.store, route='codex-developer', kind='NO_ELIGIBLE_WORK',
                                    reason='Synthetic reason')
        self.assertEqual(caught.exception.idle_note_code, 'IDLE_NOTE_ROUTE_NOT_IDLE')

    def test_one_project_gives_the_view_of_a_store_without_the_command_rule(self):
        self._put('alpha')
        self._put('alpha', 'BLOCKED', profile='agy')
        with patch.dict(os.environ):
            del os.environ[trust.PROJECT_ENV]
            plain = TaskStore(self.store.root)
        self.assertEqual(idle_route_reminder.observe_runs(self.store),
                         idle_route_reminder.observe_runs(plain))
        self.assertEqual(self._needed(), idle_route_reminder.pm_needed(plain, rescan=True))
        self.assertEqual(list(self._needed()), ['agy'])

    def test_the_scan_writes_nothing_and_parses_unchanged_records_once(self):
        own = self._put('alpha')
        self._put('beta')
        before = fingerprint_directory(self.store.root)
        # The listing of the project's Tasks reads by itself; only the scan counts.
        with patch.object(self.store, 'task_ids', return_value=[own]), \
                patch.object(self.store, '_read_raw_at',
                             wraps=self.store._read_raw_at) as reads:
            self.assertEqual(self._view(), self._view())
        self.assertEqual(reads.call_count, 2)
        self.assertEqual(fingerprint_directory(self.store.root), before)


if __name__ == '__main__':
    unittest.main()
