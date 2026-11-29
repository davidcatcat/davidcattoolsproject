"""#1019: a pending or dispatching Developer record with no live run is stale.

Offline only, on the isolated TaskStore fixtures of test_idle_route_reminder and
test_idle_route_notes. The route clock and the note clock read the same per-test
value. Synthetic test data only; no credential-shaped strings are used.
"""

import json
import os
import unittest
from datetime import timedelta
from unittest.mock import patch

from llmtool import idle_route_notes, idle_route_reminder
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore
import test_idle_route_notes as notes_fixture
import test_idle_route_reminder as fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


ROUTES = fixture.ROUTES
CODEX = 'codex-developer'
STALE = 'IDLE_ROUTES_STALE_RUN'
TIMEOUT = 600
LIMIT = 2 * TIMEOUT


def _entry(route, *task_ids):
    return {'worker': route, 'code': STALE, 'task_ids': sorted(task_ids)}


def _stale_view(route, *task_ids):
    """The view of an otherwise empty store whose ``route`` has these stale runs."""
    return {'idle': fixture._without(route), 'excused': [], 'unknown': [route],
            'stale_runs': [_entry(route, *task_ids)]}


def _busy_view(route, *task_ids):
    return {'idle': fixture._without(route),
            'busy': [{'worker': route, 'reason': 'RUNNING',
                      'task_ids': sorted(task_ids)}],
            'excused': [], 'unknown': []}


def _plain_view(*routes):
    return {'idle': fixture._without(*routes), 'excused': [], 'unknown': []}


class _StaleCase(notes_fixture._NotesCase):
    def setUp(self):
        super().setUp()
        item = patch.object(idle_route_reminder, '_now', side_effect=lambda: self.clock[0])
        item.start()
        self.addCleanup(item.stop)

    def _run(self, profile='codex', *, timeout=TIMEOUT, session=None):
        """A pending run created now, with its own recorded timeout."""
        task_id = self._record_pm(session)
        developer = self._developer(profile)
        developer.update(created_at=fixture._stamp(self.clock[0]), timeout_seconds=timeout)
        self._write_developer(task_id, developer)
        return task_id, developer

    def _stale(self, profile='codex', **options):
        """A run that is one second past its limit."""
        task_id, developer = self._run(profile, **options)
        self._advance(seconds=2 * developer['timeout_seconds'] + 1)
        return task_id, developer

    def _raw_run(self, **changes):
        """A pending record holding only what the route scan reads."""
        developer = {'provider_profile': 'codex', 'state': 'DEVELOPER_PENDING',
                     'created_at': fixture._stamp(self.clock[0]),
                     'timeout_seconds': TIMEOUT}
        developer.update(changes)
        return self._raw_record(developer)


class AgeLimitTests(_StaleCase):
    def test_a_pending_or_dispatching_run_is_busy_up_to_its_limit_then_stale(self):
        for state in ('pending', 'dispatching'):
            with self.subTest(state=state):
                task_id, developer = self._run()
                if state == 'dispatching':
                    self._dispatch(task_id, developer)
                self.assertEqual(self._view(), _busy_view(CODEX, task_id))
                self._advance(seconds=LIMIT)
                self.assertEqual(self._view(), _busy_view(CODEX, task_id))
                self._advance(seconds=1)
                self.assertEqual(self._view(), _stale_view(CODEX, task_id))
                self.store.abandon(task_id, pm_session_id=self.key,
                                   reason='Synthetic abandonment')

    def test_each_run_is_judged_by_its_own_timeout(self):
        short, _developer = self._run('codex', timeout=60)
        fresh, _developer = self._run('claude', timeout=TIMEOUT)
        self._advance(seconds=121)
        self.assertEqual(self._view(), {
            'idle': fixture._without('claude-developer', CODEX),
            'busy': [{'worker': 'claude-developer', 'reason': 'RUNNING',
                      'task_ids': [fresh]}],
            'excused': [], 'unknown': [CODEX],
            'stale_runs': [_entry(CODEX, short)]})

    def test_the_inbox_read_reports_stale_runs_without_a_view_error(self):
        task_id, _developer = self._stale()
        routes = self._read()['developer_routes']
        self.assertEqual(routes, _stale_view(CODEX, task_id))
        self.assertNotIn('error_code', routes)

    def test_every_stale_task_of_a_route_is_listed_beside_a_fresh_run(self):
        first, _developer = self._run()
        second, _developer = self._run(session=self.other_session)
        self._advance(seconds=LIMIT + 1)
        self._run()
        self.assertEqual(self._view(), _stale_view(CODEX, first, second))

    def test_two_stale_routes_are_listed_separately(self):
        codex, _developer = self._run('codex')
        agy, _developer = self._run('agy')
        self._advance(seconds=LIMIT + 1)
        self.assertEqual(self._view(), {
            'idle': fixture._without('agy', CODEX), 'excused': [],
            'unknown': ['agy', CODEX],
            'stale_runs': [_entry('agy', agy), _entry(CODEX, codex)]})

    def test_other_routes_are_judged_as_before(self):
        task_id, _developer = self._stale()
        opencode, _developer = self._run('opencode')
        # The route clock has advanced, so the assignment must be stamped at the
        # same clock to stay live rather than expire before the view is read.
        self._assign('claude-developer', 'synthetic-d6-open', now=self.clock[0])
        self._observation('agy', 'quota', 'FAIL')
        self.assertEqual(self._view(), {
            'idle': ['company-gw', 'gw-agent'],
            'busy': [{'worker': 'claude-developer', 'reason': 'ASSIGNED',
                      'task_ids': []},
                     {'worker': 'opencode-developer', 'reason': 'RUNNING',
                      'task_ids': [opencode]}],
            'excused': [{'worker': 'agy', 'code': 'WORKER_QUOTA_UNAVAILABLE'}],
            'unknown': [CODEX], 'stale_runs': [_entry(CODEX, task_id)]})

    def test_an_assignment_or_quota_failure_does_not_hide_a_stale_run(self):
        task_id, _developer = self._stale('claude')
        self._assign('claude-developer', 'synthetic-d6-open', now=self.clock[0])
        self._observation('claude-developer', 'quota', 'FAIL')
        self.assertEqual(self._view(), _stale_view('claude-developer', task_id))

    def test_a_route_the_policy_does_not_allow_is_not_listed(self):
        self._stale()
        self.policy = {CODEX: 'OWNER_PAUSED'}
        self.assertEqual(self._view(), _plain_view(CODEX))

    def test_an_abandoned_run_is_ignored(self):
        for label, age in (('within the limit', 0), ('past the limit', LIMIT + 1)):
            with self.subTest(label=label):
                task_id, _developer = self._run()
                self._advance(seconds=age)
                self.store.abandon(task_id, pm_session_id=self.key,
                                   reason='Synthetic abandonment')
                self.assertEqual(self._view(),
                                 {'idle': ROUTES, 'excused': [], 'unknown': []})

    def test_an_abandoned_record_without_a_readable_age_is_ignored(self):
        path = self._raw_run(created_at=None, timeout_seconds=None)
        value = json.loads(path.read_text(encoding='utf-8'))
        value['abandonment'] = {}
        path.write_text(json.dumps(value), encoding='utf-8')
        self.assertEqual(self._view(), {'idle': ROUTES, 'excused': [], 'unknown': []})

    def test_a_missing_or_invalid_creation_time_or_timeout_is_never_idle(self):
        cases = [('created_at', value) for value in (
            None, 1, '', 'synthetic', '2026-11-01', '2026-11-01T00:00:00',
            '2026-11-1T00:00:00Z')]
        cases += [('timeout_seconds', value) for value in (
            None, 0, -1, True, 1.5, '600', 10 ** 30)]
        for state in ('DEVELOPER_PENDING', 'DEVELOPER_DISPATCHING'):
            for field, value in cases:
                with self.subTest(state=state, field=field, value=value):
                    path = self._raw_run(state=state, **{field: value})
                    self.assertEqual(self._view(), _stale_view(CODEX, path.stem))
                    path.unlink()
        for field in ('created_at', 'timeout_seconds'):
            with self.subTest(missing=field):
                developer = {'provider_profile': 'codex', 'state': 'DEVELOPER_PENDING',
                             'created_at': fixture._stamp(self.clock[0]),
                             'timeout_seconds': TIMEOUT}
                del developer[field]
                path = self._raw_record(developer)
                self.assertEqual(self._view(), _stale_view(CODEX, path.stem))
                path.unlink()

    def test_a_stored_record_without_a_timeout_is_unknown(self):
        task_id = self._record_pm()
        developer = self._developer('codex')
        del developer['timeout_seconds']
        self._write_developer(task_id, developer)
        self.assertEqual(self._view(), _stale_view(CODEX, task_id))

    def test_only_a_finished_state_has_no_age_limit(self):
        old = fixture._stamp(self.clock[0] - timedelta(days=30))
        for state, stale in (('DEVELOPER_OUTCOME_UNKNOWN', True),
                             ('DEVELOPER_RESPONDED', False)):
            with self.subTest(state=state):
                path = self._raw_run(state=state, created_at=old)
                self.assertEqual(self._view(),
                                 _stale_view(CODEX, path.stem) if stale
                                 else _plain_view())
                path.unlink()

    def test_a_reused_scan_still_ages_a_run(self):
        task_id, _developer = self._run()
        self.assertEqual(self._view(), _busy_view(CODEX, task_id))
        self._advance(seconds=LIMIT + 1)
        unread = AssertionError('an unchanged record is not read again')
        with patch.object(self.store, '_read_at', side_effect=unread):
            for rescan in (False, True):
                with self.subTest(rescan=rescan):
                    self.assertEqual(
                        idle_route_reminder.observe(self.store, rescan=rescan),
                        _stale_view(CODEX, task_id))

    def test_an_unreadable_store_or_policy_stays_a_view_error(self):
        self._stale()
        path = self._raw_record('not-an-object')
        self.assertEqual(self._view(), {
            'idle': [], 'excused': [], 'unknown': ROUTES,
            'error_code': 'IDLE_ROUTES_STORE_UNREADABLE'})
        path.unlink()
        self.policy = {route: 'WORKER_POLICY_INVALID' for route in ROUTES}
        self.assertEqual(self._view(), {
            'idle': [], 'excused': [], 'unknown': ROUTES,
            'error_code': 'IDLE_ROUTES_POLICY_UNREADABLE'})


class StaleReminderTests(_StaleCase):
    def test_a_stale_route_is_reminded_once_per_30_minutes(self):
        self._stale()
        self.assertIn(CODEX, self._due())
        self._read()
        first = self._stored()['reminders'][CODEX]
        self.assertEqual(first, fixture._stamp(self.clock[0]))
        self._advance(minutes=29, seconds=59)
        self.assertNotIn(CODEX, self._due())
        self._read()
        self.assertEqual(self._stored()['reminders'][CODEX], first)
        self._advance(seconds=1)
        self.assertIn(CODEX, self._due())
        self._read()
        self.assertEqual(self._stored()['reminders'][CODEX],
                         fixture._stamp(self.clock[0]))

    def test_remind_returns_the_stale_route_with_the_idle_ones(self):
        self._stale()
        view, notes, due = idle_route_notes.remind(self.store)
        self.assertEqual(view['unknown'], [CODEX])
        self.assertEqual(notes, [])
        self.assertEqual(due, ROUTES)

    def test_a_run_within_its_limit_is_not_reminded(self):
        self._run()
        self._advance(seconds=LIMIT)
        self.assertNotIn(CODEX, self._due())

    def test_an_earlier_note_cannot_silence_a_stale_route(self):
        self._note()
        self._run(timeout=60)
        self._advance(seconds=121)
        self.assertIn(CODEX, self._due())
        inbox = self._read()
        self.assertNotIn('idle_route_notes', inbox)
        self.assertIn(CODEX, self._stored()['reminders'])

    def test_a_stale_route_cannot_be_noted(self):
        self._stale()
        with self.assertRaises(LLMToolError) as raised:
            self._note()
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_ROUTE_NOT_IDLE')
        self.assertFalse(self._path().exists())

    def test_closing_the_record_makes_the_route_idle_again(self):
        task_id, _developer = self._stale()
        self.store.abandon(task_id, pm_session_id=self.key, reason='Synthetic abandonment')
        self.assertEqual(self._view(), {'idle': ROUTES, 'excused': [], 'unknown': []})
        self.assertEqual(self._note()['worker'], CODEX)

    def test_unreadable_notes_keep_the_stale_runs_and_remind_nobody(self):
        task_id, _developer = self._stale()
        self._path().write_bytes(b'{')
        os.chmod(self._path(), 0o600)
        view, notes, due = idle_route_notes.remind(self.store)
        self.assertEqual(view, {
            'idle': [], 'excused': [], 'unknown': ROUTES,
            'stale_runs': [_entry(CODEX, task_id)],
            'error_code': 'IDLE_ROUTE_NOTES_UNREADABLE'})
        self.assertEqual((notes, due), ([], []))

    def test_the_reminder_writes_only_its_own_file_and_closes_nothing(self):
        task_id, _developer = self._stale()
        record = self.store.get(task_id)

        def files():
            return {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
                    for path in self.store.root.iterdir()}

        original = files()
        forbidden = AssertionError('the reminder never writes this')
        for name in ('_write', 'abandon', 'record_completion_event',
                     'record_worker_observation'):
            item = patch.object(TaskStore, name, side_effect=forbidden)
            item.start()
            self.addCleanup(item.stop)
        self._view()
        self.assertIn(CODEX, self._due())
        self.assertEqual(files(), original)
        self._read()
        after = files()
        self.assertEqual(set(after) - set(original),
                         {idle_route_notes.NOTES_NAME, idle_route_notes.NOTES_LOCK_NAME})
        self.assertEqual({name: after[name] for name in original}, original)
        self.assertEqual(self.store.get(task_id), record)


if __name__ == '__main__':
    unittest.main()
