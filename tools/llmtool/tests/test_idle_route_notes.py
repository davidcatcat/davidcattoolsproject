"""#1019: idle route notes and the repeated, rate-limited idle route reminder.

Offline only, on the isolated store and per-test dispatch policy of
test_idle_route_reminder. The note clock is replaced by a per-test value.
Synthetic test data only; no credential-shaped strings are used.
"""

import json
import os
import stat
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

import test_idle_route_reminder as fixture
from llmtool import active_pm_inbox, idle_route_notes
from llmtool.cli import main
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore

ROUTES = fixture.ROUTES
KINDS = ('NO_ELIGIBLE_WORK', 'WAITING_DEPENDENCY', 'WAITING_AUTHORIZATION',
         'WAITING_MERGE_WINDOW')
CODE = 'IDLE_ROUTES_NOTES_UNREADABLE'
UNREADABLE_VIEW = {'idle': [], 'excused': [], 'unknown': ROUTES, 'error_code': CODE}


def setUpModule():
    fixture.setUpModule()


def tearDownModule():
    fixture.tearDownModule()


class _NotesCase(fixture._Case):
    def setUp(self):
        super().setUp()
        self.now = fixture._now()
        clock = patch.object(idle_route_notes, '_utc_now', side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.path = self.store.root / idle_route_notes.NAME

    def _note(self, route, kind='NO_ELIGIBLE_WORK', reason='Synthetic reason.', ref=None):
        return idle_route_notes.record(self.store, route, kind, reason, ref)

    def _note_all(self, *routes):
        for route in routes or ROUTES:
            self._note(route)

    def _advance(self, **delta):
        self.now += timedelta(**delta)

    def _wait(self, *steps, store=None, timeout=6):
        """Run a wait on a fake clock, applying one step during each sleep."""
        ticks = [0.0]
        pending = list(steps)
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            ticks[0] += 2.0
            if pending:
                pending.pop(0)()

        result = active_pm_inbox.wait_inbox(
            self.store if store is None else store, self.key, wait=True, timeout=timeout,
            poll=2.0, clock=lambda: ticks[0], sleep=sleep)
        return result, len(sleeps)

    def assert_woken(self, outcome, routes, sleeps=0):
        result, slept = outcome
        self.assertIs(result['timed_out'], False)
        self.assertEqual(slept, sleeps)
        self.assertEqual(result['developer_routes']['reminders'], routes)

    def assert_not_woken(self, outcome):
        result, _slept = outcome
        self.assertIs(result['timed_out'], True)
        self.assertNotIn('reminders', result['developer_routes'])


class NoteTests(_NotesCase):
    def test_each_kind_is_recorded_and_shown_for_its_idle_route(self):
        for route, kind in zip(ROUTES, KINDS):
            with self.subTest(kind=kind):
                saved = self._note(route, kind, 'Synthetic reason.', '#12')
                self.assertEqual(saved, {
                    'worker': route, 'route_state': 'IDLE', 'kind': kind,
                    'reason': 'Synthetic reason.', 'ref': '#12',
                    'written_at': fixture._stamp(self.now)})
        inbox = self._read()
        self.assertEqual(inbox['status'], 'OK')
        self.assertEqual(inbox['events'], [])
        self.assertEqual(inbox['developer_routes']['idle'], ROUTES)
        self.assertEqual(inbox['developer_routes']['notes'], {
            route: {'kind': kind, 'reason': 'Synthetic reason.', 'ref': '#12',
                    'written_at': fixture._stamp(self.now), 'valid': True}
            for route, kind in zip(ROUTES, KINDS)})

    def test_the_newest_note_replaces_the_older_one(self):
        self._note('agy', 'WAITING_DEPENDENCY', 'First.', 'PR #7')
        self._advance(minutes=1)
        self._note('agy', 'WAITING_MERGE_WINDOW', 'Second.')
        self.assertEqual(self._read()['developer_routes']['notes'], {'agy': {
            'kind': 'WAITING_MERGE_WINDOW', 'reason': 'Second.',
            'written_at': fixture._stamp(self.now), 'valid': True}})

    def test_the_file_is_owner_only_and_no_task_or_event_is_written(self):
        task_id = self._record_pm()
        before = self.store.get(task_id)
        self._note('agy')
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual([path.name for path in self.store.root.glob('*.tmp')], [])
        self.assertEqual(self.store.task_ids(), [task_id])
        self.assertEqual(self.store.get(task_id), before)
        self.assertEqual(self._read()['events'], [])

    def test_invalid_input_is_refused_and_writes_nothing(self):
        good = {'worker': 'agy', 'kind': 'NO_ELIGIBLE_WORK', 'reason': 'Synthetic.',
                'ref': None}
        cases = [('IDLE_NOTE_WORKER_INVALID', {'worker': 'codex-reviewer'}),
                 ('IDLE_NOTE_WORKER_INVALID', {'worker': 'synthetic'}),
                 ('IDLE_NOTE_KIND_INVALID', {'kind': 'SYNTHETIC_KIND'})]
        cases += [('IDLE_NOTE_REASON_INVALID', {'reason': value}) for value in (
            '', '   ', 'two\nlines', 'bell\x07', 'x' * 201, None)]
        cases += [('IDLE_NOTE_REF_INVALID', {'ref': value}) for value in (
            '', '12', '#0', '#12 ', 'PR#12', 'pr #12', 'Issue #12', '#12,#13')]
        for code, change in cases:
            with self.subTest(change=change), self.assertRaises(LLMToolError) as caught:
                idle_route_notes.record(self.store, **dict(good, **change))
            self.assertEqual(caught.exception.task_store_error_code, code)
        self.assertFalse(self.path.exists())

    def test_the_task_command_records_a_note(self):
        out, errors = StringIO(), StringIO()
        with patch('llmtool.task_store.default_root', return_value=self.store.root), \
                redirect_stdout(out), redirect_stderr(errors):
            code = main(['task', 'idle-note', 'agy', '--kind', 'WAITING_AUTHORIZATION',
                         '--reason', 'Synthetic reason.', '--ref', 'PR #12'])
            refused = main(['task', 'idle-note', 'agy', '--kind', 'SYNTHETIC_KIND',
                            '--reason', 'Synthetic reason.'])
        self.assertEqual((code, refused), (0, 1))
        self.assertEqual(json.loads(out.getvalue())['ref'], 'PR #12')
        self.assertEqual(errors.getvalue(), 'llmtool: IDLE_NOTE_KIND_INVALID\n')
        self.assertEqual(self._read()['developer_routes']['notes']['agy']['kind'],
                         'WAITING_AUTHORIZATION')


class ValidityTests(_NotesCase):
    def _valid(self, route):
        return self._read()['developer_routes']['notes'][route]['valid']

    def test_a_note_is_valid_for_less_than_thirty_minutes(self):
        self._note('agy')
        self._advance(minutes=29, seconds=59)
        self.assertIs(self._valid('agy'), True)
        self._advance(seconds=1)
        self.assertIs(self._valid('agy'), False)

    def test_a_note_written_while_the_route_was_busy_is_not_valid(self):
        task_id, developer = self._pending_task('codex')
        self.assertEqual(self._note('codex-developer')['route_state'], 'NOT_IDLE')
        self._end(task_id, self._dispatch(task_id, developer))
        self.assertIs(self._valid('codex-developer'), False)

    def test_a_note_written_while_the_route_was_unknown_is_not_valid_and_wakes(self):
        path = self.store.root / (self._record_pm(self.other_session) + '.json')
        original = path.read_bytes()
        # Parses, but fails the full record check of the inbox read.
        invalid = json.dumps(dict(json.loads(original), record_sha256='0' * 64))
        doubts = (
            ('policy',
             lambda: self.policy.update({route: 'WORKER_POLICY_INVALID' for route in ROUTES}),
             self.policy.clear),
            ('file mode', lambda: os.chmod(path, 0o644), lambda: os.chmod(path, 0o600)),
            ('invalid record', lambda: path.write_bytes(invalid.encode('utf-8')),
             lambda: path.write_bytes(original)))
        for name, damage, repair in doubts:
            with self.subTest(doubt=name):
                self._advance(minutes=30)
                self._note_all(*fixture._without('agy'))
                damage()
                self.assertIn('agy', self._read()['developer_routes']['unknown'])
                self.assertEqual(self._note('agy')['route_state'], 'UNKNOWN')
                repair()
                self.assertIs(self._valid('agy'), False)
                self.assert_woken(self._wait(), ['agy'])
                # A note written once the route is seen idle is valid.
                self.assertEqual(self._note('agy')['route_state'], 'IDLE')
                self.assertIs(self._valid('agy'), True)

    def test_a_run_created_after_the_note_ends_it_without_any_read_between(self):
        self._advance(minutes=-5)
        self._note('codex-developer')
        task_id, developer = self._pending_task('codex')
        self._end(task_id, self._dispatch(task_id, developer))
        self.now = fixture._now()
        self.assertIs(self._valid('codex-developer'), False)

    def test_a_read_that_sees_the_route_not_idle_ends_the_note(self):
        self._note('agy')
        self.policy = {'agy': 'OWNER_PAUSED'}
        self.assertNotIn('notes', self._read()['developer_routes'])
        self.policy = {}
        self.assertIs(self._valid('agy'), False)
        # A note written once the route is idle again is valid.
        self._note('agy')
        self.assertIs(self._valid('agy'), True)

    def test_peek_never_writes_the_file(self):
        self._note('agy')
        self.policy = {'agy': 'OWNER_PAUSED'}
        before = (self.path.read_bytes(), self.path.stat().st_mtime_ns)
        self.assertNotIn('developer_routes',
                         active_pm_inbox.peek_inbox(self.store, self.key))
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_mtime_ns), before)

    def test_a_plain_read_records_no_reminder(self):
        self._read()
        self.assertFalse(self.path.exists())
        active_pm_inbox.wait_inbox(self.store, self.key)
        self.assertFalse(self.path.exists())

    def test_a_read_creates_no_absent_store(self):
        store = TaskStore(self.base / 'absent' / 'tasks')
        self.assertEqual(idle_route_notes.read_view(store)['idle'], ROUTES)
        self.assertFalse((self.base / 'absent').exists())


class ReminderTests(_NotesCase):
    def test_an_idle_route_wakes_the_wait_at_most_once_per_thirty_minutes(self):
        self.assert_woken(self._wait(), ROUTES)
        self._advance(minutes=29, seconds=59)
        self.assert_not_woken(self._wait())
        self._advance(seconds=1)
        self.assert_woken(self._wait(), ROUTES)

    def test_a_restarted_pm_is_reminded_again(self):
        self.assert_woken(self._wait(), ROUTES)
        restarted = TaskStore(self.store.root)
        self.assert_not_woken(self._wait(store=restarted))
        self._advance(minutes=30)
        self.assert_woken(self._wait(store=TaskStore(self.store.root)), ROUTES)

    def test_an_ignored_reminder_returns_during_one_long_wait(self):
        self.assert_woken(self._wait(), ROUTES)
        outcome = self._wait(lambda: None, lambda: self._advance(minutes=30))
        self.assert_woken(outcome, ROUTES, sleeps=2)

    def test_a_valid_note_stops_the_reminder_until_it_expires(self):
        self._note_all()
        self.assert_not_woken(self._wait())
        outcome = self._wait(lambda: self._advance(minutes=30))
        self.assert_woken(outcome, ROUTES, sleeps=1)
        self.assertIs(outcome[0]['developer_routes']['notes']['agy']['valid'], False)

    def test_only_the_route_without_a_valid_note_is_reminded(self):
        self._note_all(*fixture._without('agy'))
        self.assert_woken(self._wait(), ['agy'])

    def test_a_note_written_during_a_wait_does_not_wake_it(self):
        self.assert_woken(self._wait(), ROUTES)

        def note_after_the_window():
            self._advance(minutes=30)
            self._note_all()

        self.assert_not_woken(self._wait(note_after_the_window))

    def test_a_route_busy_and_idle_again_inside_the_window_does_not_wake(self):
        self.assert_woken(self._wait(), ROUTES)
        task_id = self._record_pm(self.other_session)
        developer = self._developer('codex')
        self.assert_not_woken(self._wait(
            lambda: self._write_developer(task_id, developer),
            lambda: self._end(task_id, self._dispatch(task_id, developer))))

    def test_a_wait_ending_for_an_event_carries_the_reminder_once(self):
        task_id = self._record_pm()
        record = self.store.get(task_id)
        active_pm_inbox.record_remote_test_event(self.store, task_id, {
            'task_id': task_id, 'run_id': record['run_id'], 'pm_session': self.key,
            'executor_task': 'synthetic-d6-task', 'source_sha': 'a' * 40,
            'modules': ['test_idle_route_notes'], 'receipt_digest': 'b' * 64})
        first, sleeps = self._wait()
        self.assertEqual((len(first['events']), sleeps), (1, 0))
        self.assertEqual(first['developer_routes']['reminders'], ROUTES)
        # The unacknowledged event ends the next wait too, without a second reminder.
        second, _sleeps = self._wait()
        self.assertEqual(len(second['events']), 1)
        self.assertNotIn('reminders', second['developer_routes'])

    def test_a_route_is_claimed_only_once(self):
        self.assertEqual(idle_route_notes.claim_reminders(self.store, ROUTES), ROUTES)
        other = TaskStore(self.store.root)
        self.assertEqual(idle_route_notes.claim_reminders(other, ROUTES), [])

    def test_excused_busy_and_paused_routes_are_never_reminded(self):
        self.policy = {'codex-developer': 'OWNER_PAUSED'}
        self._pending_task('agy')
        self._observation('claude-developer', 'quota', 'FAIL')
        self._observation('opencode-developer', 'runtime', 'FAIL', route_failure_count=3,
                          route_paused=True)
        self.assert_woken(self._wait(), ['company-gw', 'gw-agent'])
        self._advance(minutes=30)
        self.assert_woken(self._wait(), ['company-gw', 'gw-agent'])

    def test_unknown_routes_are_never_reminded(self):
        path = self.store.root / (self._record_pm(self.other_session) + '.json')
        os.chmod(path, 0o644)
        self.assert_not_woken(self._wait())
        os.chmod(path, 0o600)
        self.policy = {route: 'WORKER_POLICY_INVALID' for route in ROUTES}
        self.assert_not_woken(self._wait())
        self.assertFalse(self.path.exists())


class UnreadableFileTests(_NotesCase):
    def _damage(self, content, mode=0o600):
        self.path.write_bytes(content)
        os.chmod(self.path, mode)

    def test_an_unreadable_file_fails_closed_and_is_kept(self):
        valid = json.dumps({'schema_version': 1, 'routes': {}}).encode('ascii')
        unknown_route = json.dumps(
            {'schema_version': 1, 'routes': {'synthetic': {}}}).encode('ascii')
        bad_stamp = json.dumps({'schema_version': 1, 'routes': {
            'agy': {'reminded_at': 'synthetic'}}}).encode('ascii')
        for content, mode in ((b'', 0o600), (b'{', 0o600), (b'[]', 0o600),
                              (unknown_route, 0o600), (bad_stamp, 0o600), (valid, 0o644)):
            with self.subTest(content=content, mode=mode):
                self._damage(content, mode)
                inbox = self._read()
                self.assertEqual(inbox['status'], 'ATTENTION')
                self.assertEqual(inbox['developer_routes'], UNREADABLE_VIEW)
                outcome = self._wait()
                self.assert_not_woken(outcome)
                self.assertEqual(outcome[0]['status'], 'ATTENTION')
                self.assertEqual(outcome[0]['developer_routes'], UNREADABLE_VIEW)
                with self.assertRaises(LLMToolError) as caught:
                    self._note('agy')
                self.assertEqual(caught.exception.task_store_error_code, CODE)
                self.assertEqual(self.path.read_bytes(), content)

    def test_excused_routes_stay_excused(self):
        self._observation('claude-developer', 'quota', 'FAIL')
        self._damage(b'{')
        self.assertEqual(self._read()['developer_routes'], {
            'idle': [], 'unknown': fixture._without('claude-developer'),
            'excused': [{'worker': 'claude-developer',
                         'code': 'WORKER_QUOTA_UNAVAILABLE'}],
            'error_code': CODE})

    def test_a_file_damaged_during_a_wait_never_wakes_it(self):
        self._note_all()
        outcome = self._wait(lambda: self._damage(b'{'))
        self.assert_not_woken(outcome)
        self.assertEqual(outcome[0]['developer_routes'], UNREADABLE_VIEW)

    def test_a_reminder_that_cannot_be_stored_never_wakes_the_wait(self):
        with patch.object(TaskStore, '_write_sidecar_at',
                          side_effect=LLMToolError('synthetic write failure')):
            outcome = self._wait()
        self.assert_not_woken(outcome)
        self.assertEqual(outcome[0]['status'], 'ATTENTION')
        self.assertEqual(outcome[0]['developer_routes'], UNREADABLE_VIEW)


if __name__ == '__main__':
    unittest.main()
