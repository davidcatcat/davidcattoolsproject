"""#1019: idle Developer route notes and the once-per-30-minutes reminder.

Offline only, on the isolated TaskStore fixture of test_idle_route_reminder. The
note clock is replaced by a per-test value. Synthetic test data only; no
credential-shaped strings are used, and the sensitive screen is replaced in the
one refusal-flow test.
"""

import json
import os
import stat
import unittest
import uuid
from contextlib import redirect_stdout
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from llmtool import active_pm_inbox, idle_route_notes, idle_route_reminder
from llmtool.cli import main
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore
import test_idle_route_reminder as fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


ROUTES = fixture.ROUTES
KINDS = ['NO_ELIGIBLE_WORK', 'WAITING_DEPENDENCY', 'WAITING_AUTHORIZATION',
         'WAITING_MERGE_WINDOW']
CODEX = 'codex-developer'
UNREADABLE = 'IDLE_ROUTE_NOTES_UNREADABLE'
UNWRITABLE = 'IDLE_ROUTE_NOTES_UNWRITABLE'


class _NotesCase(fixture._Case):
    def setUp(self):
        super().setUp()
        self.clock = [fixture._now()]
        item = patch.object(idle_route_notes, '_now', side_effect=lambda: self.clock[0])
        item.start()
        self.addCleanup(item.stop)

    def _advance(self, **delta):
        self.clock[0] += timedelta(**delta)

    def _note(self, route=CODEX, kind='NO_ELIGIBLE_WORK', reason='Synthetic reason.',
              reference=None):
        return idle_route_notes.record(self.store, route=route, kind=kind, reason=reason,
                                       reference=reference)

    def _note_all(self, *without):
        for route in ROUTES:
            if route not in without:
                self._note(route)

    def _path(self):
        return self.store.root / idle_route_notes.NOTES_NAME

    def _stored(self):
        return json.loads(self._path().read_text(encoding='utf-8'))

    def _shown(self, route=CODEX):
        """The note the inbox read shows for ``route``, or None."""
        return next((note for note in self._read().get('idle_route_notes', [])
                     if note['worker'] == route), None)

    def _due(self):
        return idle_route_notes.pending(self.store, rescan=True)[2]

    def _finished_run(self, created_at=None):
        # Another PM's Task: its ended run is no terminal event that would wake this PM.
        task_id = self._record_pm(self.other_session)
        developer = self._developer('codex')
        if created_at is not None:
            developer['created_at'] = created_at
        self._write_developer(task_id, developer)
        self._end(task_id, self._dispatch(task_id, developer))
        # #3195: an ended run whose Task is open needs the PM, and a PM-needed Task
        # keeps its route from being noted. The abandoned Task is finished, so it
        # needs nothing; its run still counts in the route's finished-run identity.
        self.store.abandon(task_id, pm_session_id='pm-' + self.other_session,
                           reason='Synthetic abandonment')
        return task_id

    def _wait(self, *steps, timeout=12, store=None):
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
            self.store if store is None else store, self.key, wait=True, timeout=timeout,
            poll=2.0, clock=lambda: now[0], sleep=sleep)
        return result, len(sleeps)

    def assertWoke(self, outcome, sleeps):
        result, slept = outcome
        self.assertIs(result['timed_out'], False)
        self.assertEqual(slept, sleeps)

    def assertQuiet(self, outcome):
        self.assertIs(outcome[0]['timed_out'], True)


class RecordTests(_NotesCase):
    def test_each_kind_is_stored_and_shown_by_the_inbox_read(self):
        self.assertEqual(list(idle_route_notes.NOTE_KINDS), KINDS)
        for kind, reference in zip(KINDS, (None, '#12', 'PR #34', None)):
            with self.subTest(kind=kind):
                recorded = self._note(kind=kind, reference=reference)
                expected = {'worker': CODEX, 'kind': kind, 'reason': 'Synthetic reason.',
                            'reference': reference,
                            'noted_at': fixture._stamp(self.clock[0])}
                self.assertEqual(recorded, expected)
                inbox = self._read()
                self.assertEqual(inbox['idle_route_notes'], [dict(expected, valid=True)])
                self.assertEqual(inbox['events'], [])
                self.assertEqual(inbox['status'], 'OK')
                self.assertEqual(inbox['developer_routes']['idle'], ROUTES)

    def test_the_file_is_owner_only_and_is_not_a_completion_event(self):
        task_id = self._finished_run()
        before = self.store.get(task_id)
        self._note()
        info = self._path().stat()
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        self.assertEqual(info.st_uid, os.getuid())
        self.assertEqual([name for name in os.listdir(self.store.root)
                          if name.endswith('.tmp')], [])
        self.assertEqual(self.store.get(task_id), before)
        peek = active_pm_inbox.peek_inbox(self.store, self.key)
        self.assertEqual((peek['events'], peek['pending']), ([], []))
        self.assertNotIn('idle_route_notes', peek)

    def test_the_newest_note_replaces_the_earlier_one(self):
        self._note(reason='Synthetic first reason.')
        self._note(kind='WAITING_DEPENDENCY', reason='Synthetic second reason.')
        self.assertEqual(self._shown()['reason'], 'Synthetic second reason.')
        self.assertEqual(list(self._stored()['notes']), [CODEX])

    def test_invalid_input_is_refused_and_writes_nothing(self):
        good = {'route': CODEX, 'kind': 'NO_ELIGIBLE_WORK', 'reason': 'Synthetic reason.',
                'reference': None}
        cases = (
            ('route', 'synthetic', 'IDLE_NOTE_ROUTE_INVALID'),
            ('route', 'claude-reviewer', 'IDLE_NOTE_ROUTE_INVALID'),
            ('kind', 'SYNTHETIC_KIND', 'IDLE_NOTE_KIND_INVALID'),
            ('reason', '', 'IDLE_NOTE_REASON_INVALID'),
            ('reason', '   ', 'IDLE_NOTE_REASON_INVALID'),
            ('reason', 'two\nlines', 'IDLE_NOTE_REASON_INVALID'),
            ('reason', 'x' * 501, 'IDLE_NOTE_REASON_INVALID'),
            ('reference', '12', 'IDLE_NOTE_REFERENCE_INVALID'),
            ('reference', '#0', 'IDLE_NOTE_REFERENCE_INVALID'),
            ('reference', 'PR#3', 'IDLE_NOTE_REFERENCE_INVALID'),
            ('reference', '#3 and more', 'IDLE_NOTE_REFERENCE_INVALID'),
        )
        for field, value, code in cases:
            with self.subTest(field=field, value=value[:20]):
                with self.assertRaises(LLMToolError) as raised:
                    idle_route_notes.record(self.store, **dict(good, **{field: value}))
                self.assertEqual(raised.exception.idle_note_code, code)
        self.assertFalse(self._path().exists())

    def test_a_reason_the_screen_refuses_is_not_stored(self):
        with patch.object(idle_route_notes, '_emitted_sensitive',
                          return_value=True) as screen:
            with self.assertRaises(LLMToolError) as raised:
                self._note()
        screen.assert_called_once_with('Synthetic reason.')
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_REASON_SENSITIVE')
        self.assertFalse(self._path().exists())

    def assertNotIdleRefusal(self, route=CODEX):
        with self.assertRaises(LLMToolError) as raised:
            self._note(route)
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_ROUTE_NOT_IDLE')

    def test_a_route_that_is_not_idle_cannot_be_noted(self):
        self._pending_task('codex')
        self._assign('claude-developer', 'synthetic-d6-open')
        self._observation('opencode-developer', 'quota', 'FAIL')
        self._observation('agy', 'runtime', 'FAIL', route_failure_count=3,
                          route_paused=True)
        self.policy = {'company-gw': 'OWNER_PAUSED',
                       'gw-agent': 'OWNER_ASSIGNMENT_REQUIRED'}
        for label, route in (('busy', CODEX), ('assigned', 'claude-developer'),
                             ('quota', 'opencode-developer'), ('route pause', 'agy'),
                             ('policy pause', 'company-gw'),
                             ('assignment required', 'gw-agent')):
            with self.subTest(label=label):
                self.assertNotIdleRefusal(route)
        self.assertFalse(self._path().exists())

    def test_an_unknown_route_cannot_be_noted(self):
        self.policy = {CODEX: 'SYNTHETIC_POLICY_DOUBT'}
        self.assertNotIdleRefusal()
        self.assertFalse(self._path().exists())

    def test_a_note_refused_while_paused_does_not_quiet_the_idle_route(self):
        self._note_all(CODEX)
        self.policy = {CODEX: 'OWNER_PAUSED'}
        self.assertNotIdleRefusal()
        self.assertNotIn(CODEX, self._stored()['notes'])
        # Allowed again within 30 minutes, with no finished run in between.
        self._advance(minutes=1)
        self.assertWoke(self._wait(self.policy.clear), 1)
        self.assertEqual(list(self._stored()['reminders']), [CODEX])

    def test_a_refused_note_keeps_the_earlier_one(self):
        self._note(reason='Synthetic first reason.')
        stored = self._path().read_bytes()
        self.policy = {CODEX: 'OWNER_PAUSED'}
        self.assertNotIdleRefusal()
        self.assertEqual(self._path().read_bytes(), stored)

    def test_task_idle_note_command(self):
        store = TaskStore(self.base / 'home' / '.local' / 'state' / 'llmtool' / 'tasks')

        def run(*argv):
            out = StringIO()
            with redirect_stdout(out):
                code = main(['task', 'idle-note', *argv])
            return code, json.loads(out.getvalue())

        code, noted = run('--route', CODEX, '--kind', 'WAITING_MERGE_WINDOW', '--reason',
                          'Synthetic reason.', '--ref', 'PR #7')
        self.assertEqual((code, noted['worker'], noted['kind'], noted['reference']),
                         (0, CODEX, 'WAITING_MERGE_WINDOW', 'PR #7'))
        inbox = active_pm_inbox.read_inbox(store, self.key)
        self.assertEqual(inbox['idle_route_notes'], [dict(noted, valid=True)])
        code, refused = run('--route', CODEX, '--kind', 'SYNTHETIC_KIND', '--reason', 'x')
        self.assertEqual((code, refused), (1, {'code': 'IDLE_NOTE_KIND_INVALID'}))


class ValidityTests(_NotesCase):
    def test_a_note_is_valid_for_less_than_30_minutes(self):
        self._note()
        self._advance(minutes=29, seconds=59)
        self.assertIs(self._shown()['valid'], True)
        self.assertNotIn(CODEX, self._due())
        self._advance(seconds=1)
        self.assertIn(CODEX, self._due())
        self.assertIs(self._shown()['valid'], False)

    def test_a_note_dated_after_the_clock_is_not_valid(self):
        self._note()
        self._advance(seconds=-1)
        self.assertIs(self._shown()['valid'], False)

    def test_a_note_covers_only_its_route(self):
        self._note()
        self.assertEqual(self._due(), fixture._without(CODEX))

    def test_a_busy_route_shows_no_note_and_its_finished_run_invalidates_it(self):
        self._finished_run()
        self._note()
        task_id = self._record_pm()
        developer = self._developer('codex')
        self._write_developer(task_id, developer)
        self.assertIsNone(self._shown())
        self.assertNotIn(CODEX, self._due())
        self._end(task_id, self._dispatch(task_id, developer))
        self.assertIs(self._shown()['valid'], False)

    def test_a_run_within_the_same_second_as_the_note_invalidates_it(self):
        second = fixture._stamp(self.clock[0])
        for earlier_run in (False, True):
            with self.subTest(earlier_run=earlier_run):
                if earlier_run:
                    self._finished_run(created_at=second)
                self.assertEqual(self._note()['noted_at'], second)
                self.assertIs(self._shown()['valid'], True)
                self._finished_run(created_at=second)
                self.assertIs(self._shown()['valid'], False)

    def test_a_newer_run_with_an_older_creation_time_invalidates_the_note(self):
        self._finished_run()
        self._note()
        self._finished_run(created_at=fixture._stamp(self.clock[0] - timedelta(days=1)))
        self.assertIs(self._shown()['valid'], False)

    def test_an_abandoned_run_invalidates_the_note(self):
        self._note()
        task_id, _developer = self._pending_task('codex')
        self.store.abandon(task_id, pm_session_id=self.key, reason='Synthetic abandonment')
        self.assertIs(self._shown()['valid'], False)

    # The raw records below hold only what the route scan reads. A full inbox read
    # would count them unreadable, so these tests look through ``pending``.
    def _scanned_valid(self):
        (note,) = idle_route_notes.pending(self.store, rescan=True)[1]
        return note['valid']

    def _identified_record(self):
        path = self._raw_record({
            'provider_profile': 'codex', 'state': 'DEVELOPER_UNAVAILABLE',
            'assignment_id': uuid.uuid4().hex, 'created_at': '2026-11-01T00:00:00Z'})
        # #3195: an open ended run needs the PM and would keep the route from being
        # noted. An abandoned Task is finished; its run still counts in the identity.
        value = json.loads(path.read_text(encoding='utf-8'))
        value['abandonment'] = {'reason': 'Synthetic abandonment',
                                'abandoned_at': '2026-11-01T00:00:00Z',
                                'pm_session_id': self.key}
        path.write_text(json.dumps(value), encoding='utf-8')
        return path

    def _audit(self, path, decision):
        value = json.loads(path.read_text(encoding='utf-8'))
        value['dispatch_audit'] = [{
            'worker_key': CODEX, 'action': 'ROLE_TIMEOUT_RETRY', 'decision': decision}]
        path.write_text(json.dumps(value), encoding='utf-8')

    def test_a_run_dispatched_again_under_its_assignment_invalidates_the_note(self):
        path = self._identified_record()
        self._note()
        self.assertIs(self._scanned_valid(), True)
        self._audit(path, 'ALLOWED')
        self.assertIs(self._scanned_valid(), False)

    def test_a_refused_dispatch_keeps_the_note(self):
        path = self._identified_record()
        self._note()
        self._audit(path, 'BLOCKED')
        self.assertIs(self._scanned_valid(), True)

    def test_a_run_reassigned_off_the_route_invalidates_the_note(self):
        self._note()
        self._raw_record({
            'provider_profile': 'agy', 'state': 'DEVELOPER_RESPONDED',
            'assignment_id': uuid.uuid4().hex, 'created_at': '2026-11-01T00:00:00Z',
            'direct_handoffs': [{'old_profile': 'codex',
                                 'old_assignment': uuid.uuid4().hex}]})
        self.assertIs(self._scanned_valid(), False)

    def test_a_run_without_an_assignment_id_cannot_be_noted(self):
        self._raw_record({'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED'})
        with self.assertRaises(LLMToolError) as raised:
            self._note()
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_RUN_UNREADABLE')

    def test_an_unreadable_run_identity_leaves_no_valid_note(self):
        self._note()
        # A stored record always has an identity, so the reader is replaced here.
        with patch.object(idle_route_reminder, '_run_identity', return_value=None):
            self._finished_run()
            inbox = self._read()
        self.assertEqual(inbox['developer_routes']['idle'], ROUTES)
        self.assertEqual(inbox['status'], 'OK')
        self.assertIs(inbox['idle_route_notes'][0]['valid'], False)
        # Reminded as usual: by that read, and again after the limit.
        self.assertIn(CODEX, self._stored()['reminders'])
        self._advance(minutes=30)
        self.assertIn(CODEX, self._due())


class ReminderTests(_NotesCase):
    def test_an_idle_route_wakes_once_per_30_minutes_across_restarts(self):
        self.assertWoke(self._wait(), 0)
        self.assertEqual(sorted(self._stored()['reminders']), ROUTES)
        self.assertQuiet(self._wait())
        # A restarted PM: the limit is stored, not held in memory.
        self._advance(minutes=29, seconds=59)
        self.assertQuiet(self._wait(store=TaskStore(self.store.root)))
        # The reminder was ignored.
        self._advance(seconds=1)
        self.assertWoke(self._wait(store=TaskStore(self.store.root)), 0)
        self.assertQuiet(self._wait())

    def test_an_ignored_reminder_wakes_a_wait_in_an_unchanged_store(self):
        self._read()
        result, sleeps = self._wait(lambda: self._advance(minutes=30))
        self.assertIs(result['timed_out'], False)
        self.assertEqual(sleeps, 1)

    def test_a_clock_set_back_does_not_bypass_the_limit(self):
        for label, back in (('one second', {'seconds': 1}), ('one day', {'days': 1})):
            with self.subTest(label=label):
                self._advance(days=2)
                self.assertWoke(self._wait(), 0)
                stored = self._path().read_bytes()
                self.clock[0] -= timedelta(**back)
                self.assertEqual(self._due(), [])
                self.assertEqual(self._path().read_bytes(), stored)
                # The read does not remind; it moves the future times back to now,
                # so the routes are held for 30 minutes and no longer.
                self.assertQuiet(self._wait())
                self.assertEqual(self._stored()['reminders'],
                                 dict.fromkeys(ROUTES, fixture._stamp(self.clock[0])))
                self._advance(minutes=29, seconds=59)
                self.assertQuiet(self._wait())
                self._advance(seconds=1)
                self.assertWoke(self._wait(), 0)

    def test_each_route_has_its_own_limit(self):
        self.policy = {'claude-developer': 'OWNER_PAUSED'}
        self._read()
        self._advance(minutes=10)
        self.policy = {}
        self.assertWoke(self._wait(), 0)
        reminders = self._stored()['reminders']
        self.assertEqual(reminders['claude-developer'], fixture._stamp(self.clock[0]))
        self.assertEqual(reminders[CODEX],
                         fixture._stamp(self.clock[0] - timedelta(minutes=10)))

    def test_valid_notes_keep_the_wait_quiet_until_they_expire(self):
        self._note_all()
        self.assertQuiet(self._wait())
        self.assertEqual(self._stored()['reminders'], {})
        self.assertWoke(self._wait(lambda: self._advance(minutes=30)), 1)
        self.assertEqual(sorted(self._stored()['reminders']), ROUTES)

    def test_a_new_run_wakes_a_wait_despite_the_note(self):
        self._note_all()
        task_id, developer = self._pending_task('codex', session=self.other_session)
        running = self._dispatch(task_id, developer)
        self.assertWoke(self._wait(lambda: self._end(task_id, running)), 1)
        self.assertEqual(list(self._stored()['reminders']), [CODEX])

    def test_expired_notes_wake_while_a_newer_note_stays_valid(self):
        self._note_all(CODEX)
        self._note()
        self._advance(minutes=20)
        self._finished_run()
        self.assertWoke(self._wait(), 0)
        self._note()
        self._advance(minutes=10)
        # The other notes expired and were never reminded; codex has a valid note.
        self.assertWoke(self._wait(), 0)
        self.assertEqual(self._stored()['reminders'][CODEX],
                         fixture._stamp(self.clock[0] - timedelta(minutes=10)))

    def test_peek_writes_nothing(self):
        active_pm_inbox.peek_inbox(self.store, self.key)
        self.assertEqual(os.listdir(self.store.root), [])
        self.assertEqual(self._due(), ROUTES)
        self.assertEqual(os.listdir(self.store.root), [])

    def test_excused_and_busy_routes_are_never_reminded(self):
        self._pending_task('codex')
        self._observation('claude-developer', 'quota', 'FAIL')
        self._observation('agy', 'runtime', 'FAIL', route_failure_count=3,
                          route_paused=True)
        self.policy = {'company-gw': 'OWNER_PAUSED'}
        self.assertWoke(self._wait(), 0)
        self.assertEqual(sorted(self._stored()['reminders']),
                         ['gw-agent', 'opencode-developer'])
        self._advance(minutes=30)
        self._note('gw-agent')
        self._note('opencode-developer')
        self.assertQuiet(self._wait())

    def test_unknown_routes_are_never_reminded(self):
        self._raw_record('not-an-object')
        result, _sleeps = self._wait()
        self.assertIs(result['timed_out'], True)
        self.assertEqual(result['developer_routes']['unknown'], ROUTES)
        self.assertFalse(self._path().exists())


class FailClosedTests(_NotesCase):
    def assertDoubt(self, inbox, code):
        self.assertEqual(inbox['status'], 'ATTENTION')
        self.assertEqual(inbox['developer_routes'], {
            'idle': [], 'excused': [], 'unknown': ROUTES, 'error_code': code})
        self.assertNotIn('idle_route_notes', inbox)

    def test_an_unreadable_note_file_never_reports_a_route_idle(self):
        self._note()
        good = self._path().read_bytes()
        value = json.loads(good)
        value['notes'][CODEX]['kind'] = 'SYNTHETIC_KIND'
        versions = [(label, json.dumps({'schema_version': version, 'notes': {},
                                        'reminders': {}}).encode(), 0o600)
                    for label, version in (('boolean version', True),
                                           ('float version', 1.0))]
        for label, raw, mode in (('not json', b'{', 0o600),
                                 ('wrong shape', b'{}', 0o600),
                                 ('wrong note', json.dumps(value).encode(), 0o600),
                                 ('not owner-only', good, 0o644),
                                 *versions):
            with self.subTest(label=label):
                self._path().write_bytes(raw)
                os.chmod(self._path(), mode)
                self.assertDoubt(self._read(), UNREADABLE)
                result, sleeps = self._wait()
                self.assertDoubt(result, UNREADABLE)
                self.assertIs(result['timed_out'], True)
                self.assertEqual(sleeps, 6)
                with self.assertRaises(LLMToolError):
                    self._note()
                self.assertEqual(self._path().read_bytes(), raw)

    def test_a_file_that_becomes_unreadable_during_a_wait_does_not_wake(self):
        self._note_all()

        def damage():
            self._path().write_bytes(b'{')

        result, _sleeps = self._wait(damage)
        self.assertIs(result['timed_out'], True)
        self.assertDoubt(result, UNREADABLE)

    def test_a_reminder_that_cannot_be_stored_does_not_wake(self):
        error = LLMToolError('synthetic write failure')
        with patch.object(self.store, '_write_sidecar_at', side_effect=error):
            result, _sleeps = self._wait()
        self.assertIs(result['timed_out'], True)
        self.assertDoubt(result, UNWRITABLE)
        self.assertFalse(self._path().exists())
        self.assertWoke(self._wait(), 0)

    def test_the_view_of_the_reminder_module_is_unchanged_by_notes(self):
        self._note()
        self.assertEqual(idle_route_reminder.observe(self.store),
                         {'idle': ROUTES, 'excused': [], 'unknown': []})


if __name__ == '__main__':
    unittest.main()
