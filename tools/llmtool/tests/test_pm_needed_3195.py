"""#3195: a route with a Task that needs the PM is never silenced by an idle note.

Offline only, on the isolated TaskStore fixtures of test_idle_route_reminder and
test_idle_route_notes. Synthetic Task records only; no credential-shaped strings
are used. Where the real decision of task advance needs a state that a record
cannot be built for here, the decision is replaced by a fake that names the step
(``_needs_pm``); the tests of the real decision run it on synthetic records.
"""

import json
import os
import unittest
import uuid
from argparse import Namespace
from io import StringIO
from unittest.mock import patch

from llmtool import active_pm_inbox, idle_route_notes, idle_route_reminder
from llmtool import lineage_counts, review_repair, task_advance, task_submission_cli
from llmtool.errors import LLMToolError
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
HEAD = 'c' * 40
NO_ACTION = ('NO_PM_ACTION', [])
ATTENTION = ('DEVELOPER_ATTENTION', [])
# (profile, decision of the fake, code the PM sees): one for each listed stop.
STOPS = (
    ('agy', ('DEVELOPER_ATTENTION', []), 'DEVELOPER_ATTENTION'),
    ('claude', ('REPAIR_OUTCOME_UNKNOWN', []), 'REPAIR_OUTCOME_UNKNOWN'),
    ('codex', ('REVIEW_UNUSABLE_STOPPED', []), 'REVIEW_UNUSABLE_STOPPED'),
    ('company-gw', ('REVIEWER_ATTENTION', []), 'REVIEWER_ATTENTION'),
    ('opencode', ('STOPPED', ['REVIEW_REPAIR_PM_REQUIRED']), 'REVIEW_REPAIR_PM_REQUIRED'),
    ('codex', ('RECORD_REVIEW_RESULT', ['REVIEW_RESULT_SYNTHETIC']),
     'RECORD_REVIEW_RESULT_REFUSED'),
    # A decision that cannot be made from the records stays one for the PM.
    ('codex', (idle_route_reminder.DECISION_UNAVAILABLE, []), 'TASK_DECISION_UNAVAILABLE'),
)


def _item(task_id, code):
    return {'task_id': task_id, 'code': code}


class _PmCase(notes_fixture._NotesCase, unittest.TestCase):
    # ``unittest.TestCase`` is named directly: the Mac test selector
    # (scripts/ci_mac_modules.py ``_module_id``) only sees a direct base, and this
    # module imports ``llmtool.task_advance``, so it must be selectable.
    def _needs_pm(self, table):
        """Replace the decision: Task ID -> (step, codes); any other Task needs nothing."""
        self.pm_decision.side_effect = (
            lambda _store, record: table.get(record['task_id'], NO_ACTION))

    def _identified(self, profile, state='DEVELOPER_UNAVAILABLE', **fields):
        """A raw record: only what the route scan and ``pm_needed`` read."""
        developer = dict({
            'provider_profile': profile, 'state': state,
            'assignment_id': uuid.uuid4().hex, 'created_at': '2026-11-01T00:00:00Z'},
            **fields)
        return self._raw_record(developer).stem

    def _ended(self, profile, *, session=None):
        """A real record-pm Task whose run ended; another PM's by default."""
        task_id, developer = self._pending_task(
            profile, session=self.other_session if session is None else session)
        self._end(task_id, self._dispatch(task_id, developer))
        return task_id

    def _needed(self):
        return idle_route_reminder.pm_needed(self.store)


class DerivationTests(_PmCase):
    def test_each_listed_stop_is_reported_under_its_developer_route(self):
        table, expected = {}, {}
        for profile, decision, code in STOPS:
            task_id = self._identified(profile)
            table[task_id] = decision
            expected.setdefault(fixture.PROFILES[profile][0], []).append(_item(task_id, code))
        for items in expected.values():
            items.sort(key=lambda item: item['task_id'])
        self._needs_pm(table)
        self.assertEqual(self._needed(), expected)
        self.assertEqual(sorted(expected), ['agy', 'claude-developer', 'codex-developer',
                                            'company-gw', 'opencode-developer'])

    def test_the_other_steps_that_stop_for_the_pm_are_reported(self):
        for step in ('DEVELOPER_START_FAILED', 'REVIEW_NOT_POSTED', 'NEEDS_ATTENTION'):
            with self.subTest(step=step):
                task_id = self._identified('codex')
                self._needs_pm({task_id: (step, [])})
                self.assertEqual(self._needed(), {CODEX: [_item(task_id, step)]})
                os.unlink(self.store.root / (task_id + '.json'))

    def test_steps_that_task_advance_takes_itself_are_not_reported(self):
        steps = (('PUBLISH', []), ('DISPATCH_REVIEW', []), ('WAITING_REPAIR', []),
                 ('REPAIR_RETRY', []), ('REPAIR_REVIEW', []), ('RECORD_REVIEW_RESULT', []),
                 ('RUN_TASK_COMPLETE', []), ('READY_FOR_INTEGRATION', []),
                 ('STOPPED', ['TEST_FAIL_LIMIT_REACHED']), ('RUNNING', []))
        task_id = self._identified('codex')
        for step in steps:
            with self.subTest(step=step):
                self._needs_pm({task_id: step})
                self.assertEqual(self._needed(), {})

    def test_a_task_with_a_live_repair_is_not_reported(self):
        task_id = self._identified('codex')
        self._needs_pm({task_id: ('WAITING_REPAIR', [])})
        self.assertEqual(self._needed(), {})

    def test_an_unreadable_record_is_reported_for_every_route(self):
        task_id = self._record_pm(self.other_session)
        readable = self._ended('codex')
        original = self.store._read_at

        def read_at(directory, other, **options):
            if other == task_id:
                raise LLMToolError('synthetic unreadable record')
            return original(directory, other, **options)

        self.pm_decision.side_effect = lambda _store, _record: ATTENTION
        with patch.object(self.store, '_read_at', side_effect=read_at):
            needed = self._needed()
        self.assertEqual(needed[CODEX], sorted(
            [_item(task_id, 'TASK_RECORD_UNAVAILABLE'),
             _item(readable, 'DEVELOPER_ATTENTION')], key=lambda item: item['task_id']))
        self.assertEqual({route: items for route, items in needed.items() if route != CODEX},
                         {route: [_item(task_id, 'TASK_RECORD_UNAVAILABLE')]
                          for route in ROUTES if route != CODEX})

    def test_a_decision_that_fails_is_reported(self):
        task_id = self._identified('agy')
        for label, effect in (('raises', RuntimeError('synthetic')),
                              ('no step', lambda _store, _record: 'DEVELOPER_ATTENTION'),
                              ('no codes', lambda _store, _record: ('PUBLISH', None))):
            with self.subTest(label=label):
                self.pm_decision.side_effect = effect
                self.assertEqual(self._needed(),
                                 {'agy': [_item(task_id, 'TASK_DECISION_UNAVAILABLE')]})

    def test_a_task_that_is_closed_or_has_no_developer_run_is_not_reported(self):
        abandoned = self._ended('codex')
        self.store.abandon(abandoned, pm_session_id='pm-' + self.other_session,
                           reason='Synthetic abandonment')
        waiting = self._record_pm(self.other_session)
        open_task = self._ended('agy')
        self.pm_decision.side_effect = lambda _store, _record: ATTENTION
        self.assertEqual(self._needed(), {'agy': [_item(open_task, 'DEVELOPER_ATTENTION')]})
        self.assertNotIn(waiting, [item['task_id'] for items in self._needed().values()
                                   for item in items])

    def _repair_pair(self, repair_profile):
        repair_id = self._ended(repair_profile)
        parent = self._identified('codex', 'DEVELOPER_RESPONDED')
        path = self.store.root / (parent + '.json')
        value = json.loads(path.read_text(encoding='utf-8'))
        value['review_repair_claims'] = [{
            'repair_task_id': repair_id, 'state': 'DISPATCHED', 'head_sha': HEAD}]
        path.write_text(json.dumps(value), encoding='utf-8')
        return parent, repair_id

    def test_the_repair_task_of_another_task_is_decided_by_that_task(self):
        repair_id = self._ended('agy')
        self.pm_decision.side_effect = lambda _store, _record: ATTENTION
        self.assertEqual(self._needed(), {'agy': [_item(repair_id, 'DEVELOPER_ATTENTION')]})
        parent, repair_id = self._repair_pair('agy')
        self._needs_pm({parent: NO_ACTION, repair_id: ATTENTION})
        self.assertEqual(self._needed(), {})

    def _close(self, task_id):
        path = self.store.root / (task_id + '.json')
        value = json.loads(path.read_text(encoding='utf-8'))
        value['lineage'] = {'state': 'CLOSED'}
        path.write_text(json.dumps(value), encoding='utf-8')

    def _unreadable_repair(self, repair_id):
        """A store read that fails for the repair Task only."""
        original = self.store._read_at

        def read_at(directory, other, **options):
            if other == repair_id:
                raise LLMToolError('synthetic unreadable record')
            return original(directory, other, **options)

        return patch.object(self.store, '_read_at', side_effect=read_at)

    def test_a_repair_task_named_only_by_a_closed_task_is_judged_on_its_own(self):
        parent, repair_id = self._repair_pair('agy')
        self._close(parent)
        self._needs_pm({repair_id: ATTENTION})
        self.assertEqual(self._needed(), {'agy': [_item(repair_id, 'DEVELOPER_ATTENTION')]})

    def test_an_unreadable_repair_task_of_a_closed_task_is_reported(self):
        parent, repair_id = self._repair_pair('agy')
        self._close(parent)
        self._needs_pm({})
        with self._unreadable_repair(repair_id):
            needed = self._needed()
        self.assertEqual(needed, {route: [_item(repair_id, 'TASK_RECORD_UNAVAILABLE')]
                                  for route in ROUTES})

    def test_an_unreadable_repair_task_of_a_task_with_no_outcome_is_reported(self):
        parent, repair_id = self._repair_pair('agy')
        self._needs_pm({parent: NO_ACTION})
        with self._unreadable_repair(repair_id):
            needed = self._needed()
        self.assertEqual(needed, {route: [_item(repair_id, 'TASK_RECORD_UNAVAILABLE')]
                                  for route in ROUTES})

    def test_an_unreadable_repair_task_is_left_to_the_task_that_reports(self):
        parent, repair_id = self._repair_pair('agy')
        self._needs_pm({parent: ATTENTION})
        with self._unreadable_repair(repair_id):
            needed = self._needed()
        self.assertEqual(needed, {CODEX: [_item(parent, 'DEVELOPER_ATTENTION')]})

    def test_a_dispatched_repair_adds_its_own_route(self):
        parent, repair_id = self._repair_pair('agy')
        self._needs_pm({parent: ATTENTION, repair_id: ATTENTION})
        self.assertEqual(self._needed(), {
            'agy': [_item(parent, 'DEVELOPER_ATTENTION')],
            CODEX: [_item(parent, 'DEVELOPER_ATTENTION')]})

    def test_it_writes_nothing(self):
        task_id = self._ended('codex')
        self._needs_pm({task_id: ATTENTION})
        before = {path.name: path.read_bytes() for path in self.store.root.iterdir()}
        self.assertEqual(self._needed(), {CODEX: [_item(task_id, 'DEVELOPER_ATTENTION')]})
        self.assertEqual({path.name: path.read_bytes() for path in self.store.root.iterdir()},
                         before)


class IdleNoteRefusalTests(_PmCase):
    def test_the_note_is_refused_with_the_tasks_and_nothing_is_recorded(self):
        task_id = self._finished_run()
        self._needs_pm({task_id: ATTENTION})
        with self.assertRaises(LLMToolError) as raised:
            self._note()
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_PM_NEEDED')
        self.assertEqual(raised.exception.idle_note_tasks,
                         [_item(task_id, 'DEVELOPER_ATTENTION')])
        self.assertFalse(self._path().exists())
        # Another route is judged as before.
        self._note('agy')
        self.assertEqual(list(self._stored()['notes']), ['agy'])

    def test_the_command_prints_the_fixed_code_and_the_tasks(self):
        task_id = self._finished_run()
        self._needs_pm({task_id: ('STOPPED', ['REVIEW_REPAIR_PM_REQUIRED'])})
        out = StringIO()
        code = idle_route_notes.run_idle_note(
            Namespace(route=CODEX, kind='NO_ELIGIBLE_WORK', reason='Synthetic reason.',
                      reference=None), store=self.store, stdout=out)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue()), {
            'code': 'IDLE_NOTE_PM_NEEDED',
            'tasks': [_item(task_id, 'REVIEW_REPAIR_PM_REQUIRED')]})
        self.assertFalse(self._path().exists())

    def test_a_route_whose_task_no_longer_needs_the_pm_can_be_noted(self):
        task_id = self._finished_run()
        self._needs_pm({task_id: ATTENTION})
        with self.assertRaises(LLMToolError):
            self._note()
        self._needs_pm({})
        self.assertEqual(self._note()['worker'], CODEX)

    def test_a_route_that_is_not_idle_keeps_its_own_refusal(self):
        task_id = self._finished_run()
        self._pending_task('codex')
        self._needs_pm({task_id: ATTENTION})
        with self.assertRaises(LLMToolError) as raised:
            self._note()
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_ROUTE_NOT_IDLE')

    def test_tasks_that_cannot_be_listed_refuse_the_note(self):
        with patch.object(idle_route_reminder, 'pm_needed',
                          side_effect=OSError('synthetic')):
            with self.assertRaises(LLMToolError) as raised:
                self._note()
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_PM_NEEDED_UNKNOWN')
        self.assertFalse(self._path().exists())


class InboxViewTests(_PmCase):
    def test_the_inbox_shows_the_tasks_per_route(self):
        codex = self._ended('codex')
        agy = self._ended('agy')
        self._needs_pm({codex: ATTENTION, agy: ('STOPPED', ['REVIEW_REPAIR_PM_REQUIRED'])})
        routes = self._read()['developer_routes']
        self.assertEqual(routes['idle'], ROUTES)
        self.assertEqual(routes['pm_needed'], [
            {'worker': 'agy', 'count': 1,
             'tasks': [_item(agy, 'REVIEW_REPAIR_PM_REQUIRED')]},
            {'worker': CODEX, 'count': 1, 'tasks': [_item(codex, 'DEVELOPER_ATTENTION')]}])

    def test_the_command_prints_the_view_and_a_route_without_a_task_has_none(self):
        task_id = self._ended('codex')
        self.assertNotIn('pm_needed', self._read()['developer_routes'])
        self._needs_pm({task_id: ATTENTION})
        out = StringIO()
        code = task_submission_cli.run_task_inbox(
            Namespace(pm_session=self.session, wait=False, timeout=0, wake_on_new=False),
            store=self.store, stdout=out)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())['developer_routes']['pm_needed'], [
            {'worker': CODEX, 'count': 1, 'tasks': [_item(task_id, 'DEVELOPER_ATTENTION')]}])

    def test_peek_does_not_show_it(self):
        self._needs_pm({self._ended('codex'): ATTENTION})
        self.assertNotIn('developer_routes', active_pm_inbox.peek_inbox(self.store, self.key))

    def test_a_list_is_bounded_and_counted(self):
        ids = [self._identified('codex') for _ in range(idle_route_notes.MAX_LISTED_TASKS + 3)]
        self.pm_decision.side_effect = lambda _store, _record: ATTENTION
        shown = idle_route_notes.pending(self.store, rescan=True)[0]['pm_needed']
        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0]['count'], len(ids))
        self.assertEqual(len(shown[0]['tasks']), idle_route_notes.MAX_LISTED_TASKS)

    def test_tasks_that_cannot_be_listed_leave_no_route_idle(self):
        with patch.object(idle_route_reminder, 'pm_needed',
                          side_effect=OSError('synthetic')):
            inbox = self._read()
        self.assertEqual(inbox['status'], 'ATTENTION')
        self.assertEqual(inbox['developer_routes'], {
            'idle': [], 'excused': [], 'unknown': ROUTES,
            'error_code': 'IDLE_ROUTE_PM_NEEDED_UNREADABLE'})
        self.assertFalse(self._path().exists())


class UnreadableTaskTests(_PmCase):
    """F2: an unreadable Task keeps every route unknown and is still listed."""

    UNREADABLE = 'TASK_RECORD_UNAVAILABLE'

    def _unreadable(self):
        """A Task of another PM whose record file is not owner-only, so it cannot be read."""
        task_id = self._record_pm(self.other_session)
        os.chmod(self.store.root / (task_id + '.json'), 0o644)
        return task_id

    def _every_route(self, task_id):
        return [{'worker': route, 'count': 1, 'tasks': [_item(task_id, self.UNREADABLE)]}
                for route in ROUTES]

    def test_the_inbox_lists_it_under_every_route_and_leaves_no_route_idle(self):
        task_id = self._unreadable()
        inbox = self._read()
        self.assertEqual(inbox['status'], 'ATTENTION')
        routes = inbox['developer_routes']
        self.assertEqual(routes['idle'], [])
        self.assertEqual(routes['unknown'], ROUTES)
        self.assertEqual(routes['error_code'], 'IDLE_ROUTES_STORE_UNREADABLE')
        self.assertEqual(routes['pm_needed'], self._every_route(task_id))
        self.assertNotIn('idle_route_notes', inbox)
        self.assertFalse(self._path().exists())

    def test_pending_lists_it_and_remembers_no_note_or_reminder(self):
        task_id = self._unreadable()
        for options in ({'unreadable_records': True, 'rescan': True}, {'rescan': True}):
            with self.subTest(options=options):
                view, notes, due = idle_route_notes.pending(self.store, **options)
                self.assertEqual(view['pm_needed'], self._every_route(task_id))
                self.assertEqual(view['unknown'], ROUTES)
                self.assertEqual(view['idle'], [])
                self.assertEqual((notes, due), ([], []))
        self.assertFalse(self._path().exists())

    def test_the_idle_note_is_refused_with_the_task_and_nothing_is_recorded(self):
        task_id = self._unreadable()
        for route in ROUTES:
            with self.subTest(route=route):
                with self.assertRaises(LLMToolError) as raised:
                    self._note(route)
                self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_PM_NEEDED')
                self.assertEqual(raised.exception.idle_note_tasks,
                                 [_item(task_id, self.UNREADABLE)])
        self.assertFalse(self._path().exists())

    def test_the_command_prints_the_fixed_code_and_the_unreadable_task(self):
        task_id = self._unreadable()
        out = StringIO()
        code = idle_route_notes.run_idle_note(
            Namespace(route=CODEX, kind='NO_ELIGIBLE_WORK', reason='Synthetic reason.',
                      reference=None), store=self.store, stdout=out)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue()), {
            'code': 'IDLE_NOTE_PM_NEEDED', 'tasks': [_item(task_id, self.UNREADABLE)]})
        self.assertFalse(self._path().exists())

    def test_tasks_that_cannot_be_listed_name_no_task_and_keep_the_fixed_refusal(self):
        self._unreadable()
        with patch.object(self.store, 'task_ids',
                          side_effect=LLMToolError('synthetic store failure')):
            view, notes, due = idle_route_notes.pending(self.store, rescan=True)
            self.assertNotIn('pm_needed', view)
            self.assertEqual(view['unknown'], ROUTES)
            self.assertEqual((notes, due), ([], []))
            with self.assertRaises(LLMToolError) as raised:
                self._note()
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_RUN_UNREADABLE')
        self.assertIsNone(raised.exception.idle_note_tasks)
        self.assertFalse(self._path().exists())

    def test_a_listing_that_fails_after_the_scan_names_no_task(self):
        self._unreadable()
        with patch.object(idle_route_reminder, 'pm_needed',
                          side_effect=OSError('synthetic')):
            inbox = self._read()
            with self.assertRaises(LLMToolError) as raised:
                self._note()
        self.assertNotIn('pm_needed', inbox['developer_routes'])
        self.assertEqual(inbox['developer_routes']['error_code'],
                         'IDLE_ROUTES_STORE_UNREADABLE')
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_RUN_UNREADABLE')
        self.assertIsNone(raised.exception.idle_note_tasks)

    def test_the_policy_in_doubt_still_lists_the_tasks(self):
        task_id = self._finished_run()
        self._needs_pm({task_id: ATTENTION})
        self.policy = {route: 'WORKER_POLICY_INVALID' for route in ROUTES}
        routes = idle_route_notes.pending(self.store, rescan=True)[0]
        self.assertEqual(routes['error_code'], 'IDLE_ROUTES_POLICY_UNREADABLE')
        self.assertEqual(routes['idle'], [])
        self.assertEqual(routes['pm_needed'], [
            {'worker': CODEX, 'count': 1, 'tasks': [_item(task_id, 'DEVELOPER_ATTENTION')]}])

    def test_unreadable_notes_keep_the_tasks_listed(self):
        task_id = self._finished_run()
        self._needs_pm({task_id: ATTENTION})
        self._path().write_bytes(b'{')
        os.chmod(self._path(), 0o600)
        routes = self._read()['developer_routes']
        self.assertEqual(routes['error_code'], 'IDLE_ROUTE_NOTES_UNREADABLE')
        self.assertEqual(routes['idle'], [])
        self.assertEqual(routes['pm_needed'], [
            {'worker': CODEX, 'count': 1, 'tasks': [_item(task_id, 'DEVELOPER_ATTENTION')]}])

    def test_it_writes_nothing(self):
        self._unreadable()
        self._read()  # any cache the inbox read keeps is made before the snapshot
        before = {path.name: path.read_bytes() for path in self.store.root.iterdir()}
        self._read()
        idle_route_notes.pending(self.store, unreadable_records=True, rescan=True)
        with self.assertRaises(LLMToolError):
            self._note()
        self.assertEqual({path.name: path.read_bytes() for path in self.store.root.iterdir()},
                         before)


class ReminderTests(_PmCase):
    def test_a_stored_note_does_not_silence_a_route_with_such_a_task(self):
        task_id = self._finished_run()
        self._note()
        self._note('agy')
        self.assertIs(self._shown()['valid'], True)
        self.assertNotIn(CODEX, self._due())
        self._needs_pm({task_id: ATTENTION})
        # Reading ``pending`` writes nothing; the route is due, the other is not.
        self.assertIn(CODEX, self._due())
        self.assertNotIn('agy', self._due())
        self.assertIs(self._shown()['valid'], False)
        self.assertIs(self._shown('agy')['valid'], True)
        # Reminded by that read, and again only after 30 minutes.
        self.assertNotIn(CODEX, self._due())
        self._advance(minutes=29, seconds=59)
        self.assertNotIn(CODEX, self._due())
        self._advance(seconds=1)
        self.assertIn(CODEX, self._due())
        self.assertEqual(self._stored()['notes'][CODEX]['kind'], 'NO_ELIGIBLE_WORK')

    def test_a_route_with_a_note_and_no_such_task_stays_quiet(self):
        self._finished_run()
        self._note_all()
        self.assertQuiet(self._wait())
        self.assertEqual(self._stored()['reminders'], {})

    def test_a_wait_returns_when_a_task_starts_to_need_the_pm(self):
        task_id = self._finished_run()
        self._note_all()
        self.assertQuiet(self._wait())
        outcome = self._wait(lambda: self._needs_pm({task_id: ATTENTION}))
        self.assertWoke(outcome, 1)
        self.assertEqual([item['worker'] for item in
                          outcome[0]['developer_routes']['pm_needed']], [CODEX])
        self.assertEqual(list(self._stored()['reminders']), [CODEX])

    def _wake_wait(self, *steps, timeout=12):
        now = [0.0]
        pending = list(steps)

        def sleep(_seconds):
            now[0] += 2.0
            if pending:
                pending.pop(0)()

        return active_pm_inbox.wait_inbox(
            self.store, self.key, wait=True, timeout=timeout, poll=2.0,
            clock=lambda: now[0], sleep=sleep, wake_on_new=True)

    def test_wake_on_new_returns_only_for_a_task_that_newly_needs_the_pm(self):
        task_id = self._finished_run()
        self._needs_pm({task_id: ATTENTION})
        # Standing at the start: no wake.
        self.assertEqual(self._wake_wait()['wake_reason'], {'kind': 'TIMEOUT'})
        self._needs_pm({})
        result = self._wake_wait(lambda: self._needs_pm({task_id: ATTENTION}))
        self.assertIs(result['timed_out'], False)
        self.assertEqual(result['wake_reason'], {
            'kind': 'PM_NEEDED', 'worker': CODEX, 'task_id': task_id,
            'code': 'DEVELOPER_ATTENTION'})


class UnreadableWakeTests(_PmCase):
    def test_wake_on_new_returns_for_a_task_record_that_becomes_unreadable(self):
        made = []

        def damage():
            task_id = self._record_pm(self.other_session)
            os.chmod(self.store.root / (task_id + '.json'), 0o644)
            made.append(task_id)

        now = [0.0]
        steps = [damage]

        def sleep(_seconds):
            now[0] += 2.0
            if steps:
                steps.pop(0)()

        result = active_pm_inbox.wait_inbox(
            self.store, self.key, wait=True, timeout=12, poll=2.0,
            clock=lambda: now[0], sleep=sleep, wake_on_new=True)
        self.assertIs(result['timed_out'], False)
        self.assertEqual(result['wake_reason'], {
            'kind': 'PM_NEEDED', 'worker': 'agy', 'task_id': made[0],
            'code': 'TASK_RECORD_UNAVAILABLE'})


class RealDecisionTests(fixture._Case, unittest.TestCase):
    """The real decision, on synthetic records."""

    fake_pm_decision = False

    def _needed(self, **options):
        return idle_route_reminder.pm_needed(self.store, **options)

    def _ended(self, profile='codex'):
        task_id, developer = self._pending_task(profile, session=self.other_session)
        running = self._dispatch(task_id, developer)
        self._end(task_id, running)
        return task_id, running

    def _parent(self, repair_id):
        """A raw Task whose reviewer failed the PR head and whose repair is ``repair_id``."""
        task_id = uuid.uuid4().hex
        path = self.store.root / (task_id + '.json')
        path.write_text(json.dumps({
            'task_id': task_id,
            'developer': {'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED',
                          'assignment_id': uuid.uuid4().hex,
                          'created_at': '2026-11-01T00:00:00Z'},
            'published_pr': {'pr': 7, 'head_sha': HEAD},
            'review_dispatch_claim': [{'pr': 7, 'head_sha': HEAD, 'version': 1,
                                       'state': 'COMPLETED'}],
            'completion_events': [{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                                   'outcome': 'REVIEW_FAIL', 'findings_count': 2}],
            'review_repair_claims': [{'repair_task_id': repair_id, 'state': 'DISPATCHED',
                                      'head_sha': HEAD}]}), encoding='utf-8')
        os.chmod(path, 0o600)
        return task_id

    def test_an_ended_run_needs_the_pm_and_a_live_or_answered_one_does_not(self):
        pending, _developer = self._pending_task('claude', session=self.other_session)
        running, developer = self._pending_task('agy', session=self.other_session)
        self._dispatch(running, developer)
        responded = self._raw_record({
            'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED',
            'assignment_id': uuid.uuid4().hex, 'created_at': '2026-11-01T00:00:00Z'}).stem
        self.assertEqual(self._needed(), {})
        ended, _ran = self._ended()
        self.assertEqual(self._needed(), {CODEX: [
            {'task_id': ended, 'code': 'DEVELOPER_ATTENTION'}]})
        self.assertNotIn(responded, [item['task_id'] for items in self._needed().values()
                                     for item in items])
        self.assertNotIn(pending, [item['task_id'] for items in self._needed().values()
                                   for item in items])
        self.store.abandon(ended, pm_session_id='pm-' + self.other_session,
                           reason='Synthetic abandonment')
        self.assertEqual(self._needed(), {})

    def test_a_live_repair_is_not_reported_for_its_task_or_for_itself(self):
        repair_id, _developer = self._pending_task('codex', session=self.other_session)
        parent = self._parent(repair_id)
        self.assertEqual(self._needed(), {})
        # The parent alone, with a repair Task that cannot be read, needs the PM.
        os.unlink(self.store.root / (repair_id + '.json'))
        self.assertEqual(self._needed(), {CODEX: [
            {'task_id': parent, 'code': 'DEVELOPER_ATTENTION'}]})

    def test_the_answer_is_reused_while_the_records_are_unchanged(self):
        task_id, running = self._ended()
        with patch.object(task_advance, 'decide', side_effect=task_advance.decide) as decide:
            first = self._needed()
            self.assertEqual(self._needed(), first)
            self.assertEqual(decide.call_count, 1)
            self._end(task_id, running, 'CODEX_SYNTHETIC_OTHER')
            # A caller that knows the store is unchanged reuses the last answer.
            self.assertEqual(self._needed(rescan=False), first)
            self.assertEqual(decide.call_count, 1)
            self.assertEqual(self._needed(), first)
            self.assertEqual(decide.call_count, 2)


DIGEST = 'd' * 64
OTHER_HEAD = 'e' * 40
REPAIR_STOP = 'REVIEW_REPAIR_PM_REQUIRED'
REFUSED = 'RECORD_REVIEW_RESULT_REFUSED'


class _StoredCase(fixture._Case, unittest.TestCase):
    """The real decision on synthetic records written straight into the store."""

    fake_pm_decision = False

    def _needed(self, **options):
        return idle_route_reminder.pm_needed(self.store, **options)

    def _write(self, **fields):
        task_id = uuid.uuid4().hex
        value = {'task_id': task_id,
                 'developer': {'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED',
                               'assignment_id': uuid.uuid4().hex,
                               'created_at': '2026-11-01T00:00:00Z'},
                 'published_pr': {'pr': 7, 'head_sha': HEAD}}
        value.update(fields)
        path = self.store.root / (task_id + '.json')
        path.write_text(json.dumps(value), encoding='utf-8')
        os.chmod(path, 0o600)
        return task_id

    def _snapshot(self):
        return {str(path.relative_to(self.base)): path.read_bytes()
                for path in sorted(self.base.rglob('*')) if path.is_file()}


class ReviewRepairStopTests(_StoredCase):
    """F1: the repair dispatcher's stop for the PM, read from stored claims."""

    def _claim(self, state='FAILED', head=HEAD, **fields):
        return dict({'repair_task_id': uuid.uuid4().hex, 'state': state, 'pr': 7,
                     'head_sha': head, 'version': 1, 'attempt': 1, 'family': 'pr-7'},
                    **fields)

    def _failed_review(self, claims, version=1, **fields):
        """A Task whose reviewer failed the PR head (review ``version``), with these
        repair claims."""
        return self._write(
            review_dispatch_claim=[{'pr': 7, 'head_sha': HEAD, 'version': version,
                                    'state': 'COMPLETED'}],
            completion_events=[{'source': 'REVIEWER', 'source_sha': HEAD, 'version': version,
                                'outcome': 'REVIEW_FAIL', 'findings_count': 2}],
            review_repair_claims=claims, **fields)

    def _stop(self, task_id):
        return {'task_id': task_id, 'code': REPAIR_STOP}

    def test_a_first_repair_is_left_to_task_advance(self):
        self._failed_review([])
        self.assertEqual(self._needed(), {})

    def test_a_repair_after_a_spent_one_needs_the_pm(self):
        task_id = self._failed_review([self._claim('FAILED')])
        self.assertEqual(self._needed(), {CODEX: [self._stop(task_id)]})

    def test_a_repair_after_a_spent_one_on_another_head_needs_the_pm(self):
        task_id = self._failed_review([self._claim('FAILED', head=OTHER_HEAD)])
        self.assertEqual(self._needed(), {CODEX: [self._stop(task_id)]})

    def test_a_retry_of_a_dispatched_repair_needs_the_pm(self):
        repair_id, _developer = self._pending_task('codex', session=self.other_session)
        task_id = self._failed_review([self._claim('DISPATCHED', repair_task_id=repair_id)])
        # The repair Task is read as ended without a usable change: advance would
        # retry it, and the dispatcher refuses an automatic retry.
        with patch.object(task_advance, 'derive_repair_state', return_value='UNAVAILABLE'):
            self.assertEqual(self._needed(), {CODEX: [self._stop(task_id)]})

    def test_the_replay_of_the_only_live_claim_is_left_to_task_advance(self):
        self._failed_review([self._claim('CLAIMED')])
        self.assertEqual(self._needed(), {})

    def test_a_live_claim_of_an_older_verdict_version_needs_the_pm(self):
        # The reviewer failed the head again (v2); the only repair claim is the v1
        # one. repair_review finds no claim of the v2 packet, so it is no replay and
        # the dispatcher refuses (the chain's count is already 1).
        task_id = self._failed_review([self._claim('CLAIMED', version=1)], version=2)
        self.assertEqual(self._needed(), {CODEX: [self._stop(task_id)]})

    def test_a_live_claim_of_a_newer_version_than_the_failed_verdict_needs_the_pm(self):
        task_id = self._failed_review([self._claim('UNKNOWN', version=3)], version=2)
        self.assertEqual(self._needed(), {CODEX: [self._stop(task_id)]})

    def test_the_replay_of_the_live_claim_of_the_failed_verdict_version_is_left_to_advance(self):
        self._failed_review([self._claim('CLAIMED', version=2)], version=2)
        self.assertEqual(self._needed(), {})

    def test_the_failed_verdict_version_is_that_of_the_newest_review_claim(self):
        # Two review claims on the head: the packet names the newer one (v2), so
        # the v1 repair claim is no replay and the v2 one is.
        older = {'pr': 7, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED'}
        newer = dict(older, version=2)
        events = [{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 2,
                   'outcome': 'REVIEW_FAIL', 'findings_count': 2}]
        stale = self._write(review_dispatch_claim=[older, newer], completion_events=events,
                            review_repair_claims=[self._claim('CLAIMED', version=1)])
        self.assertEqual(self._needed(), {CODEX: [self._stop(stale)]})
        os.unlink(self.store.root / (stale + '.json'))
        self._write(review_dispatch_claim=[older, newer], completion_events=events,
                    review_repair_claims=[self._claim('CLAIMED', version=2)])
        self.assertEqual(self._needed(), {})

    def test_a_verdict_version_that_cannot_be_read_leaves_the_replay_unproven(self):
        # review_repair._failed_event admits only versions 1..9999, so a claim of
        # another version is never proven to be the one the dispatcher replays.
        for label, version in (('zero', 0), ('too large', 10000)):
            with self.subTest(label=label):
                task_id = self._failed_review([self._claim('CLAIMED', version=version)],
                                              version=version)
                self.assertEqual(self._needed(), {CODEX: [self._stop(task_id)]})
                os.unlink(self.store.root / (task_id + '.json'))

    def test_a_replay_with_another_claim_in_the_chain_needs_the_pm(self):
        task_id = self._failed_review([self._claim('FAILED', head=OTHER_HEAD),
                                       self._claim('CLAIMED')])
        self.assertEqual(self._needed(), {CODEX: [self._stop(task_id)]})

    def test_an_ec2_family_claim_is_not_a_review_repair(self):
        self._failed_review([self._claim('FAILED', family='pr-7-ec2')])
        self.assertEqual(self._needed(), {})

    def test_a_chain_in_doubt_counts_as_used(self):
        # The Task continues a Task that does not exist: the count is UNKNOWN.
        task_id = self._failed_review([], continues='f' * 32)
        self.assertEqual(self._needed(), {CODEX: [self._stop(task_id)]})

    def test_a_count_from_the_rest_of_the_chain_is_used(self):
        task_id = self._failed_review([self._claim('CLAIMED')])
        for count, expected in ((1, {}), (2, {CODEX: [self._stop(task_id)]}),
                                (lineage_counts.UNKNOWN, {CODEX: [self._stop(task_id)]})):
            with self.subTest(count=count):
                with patch.object(lineage_counts, 'chain_review_repairs',
                                  return_value=count):
                    self.assertEqual(self._needed(), expected)

    def test_the_answer_is_not_reused_for_a_change_outside_the_task(self):
        task_id = self._failed_review([self._claim('CLAIMED')])
        with patch.object(lineage_counts, 'chain_review_repairs', side_effect=[1, 2]):
            self.assertEqual(self._needed(), {})
            # No record changed, yet the chain count did: the Task is judged again.
            self.assertEqual(self._needed(), {CODEX: [self._stop(task_id)]})

    def test_the_dispatcher_is_not_called_and_nothing_is_claimed_or_written(self):
        # One Task only: the chain count reads every other Task with a validated read.
        task_id = self._failed_review([self._claim('FAILED')])
        before = self._snapshot()
        with patch.object(review_repair, 'repair_review',
                          side_effect=AssertionError('dispatcher called')) as dispatcher, \
                patch.object(lineage_counts, 'acquire_chain_lock',
                             side_effect=AssertionError('chain lock taken')) as lock:
            needed = self._needed()
        self.assertEqual(needed, {CODEX: [self._stop(task_id)]})
        dispatcher.assert_not_called()
        lock.assert_not_called()
        self.assertEqual(self._snapshot(), before)

    def test_an_unknown_repair_outcome_is_reported_by_the_real_decision(self):
        repair_id, _developer = self._pending_task('codex', session=self.other_session)
        task_id = self._failed_review([self._claim('DISPATCHED', repair_task_id=repair_id)])
        with patch.object(task_advance, 'derive_repair_state', return_value='UNKNOWN'):
            self.assertEqual(self._needed(), {CODEX: [
                {'task_id': task_id, 'code': 'REPAIR_OUTCOME_UNKNOWN'}]})


class StoredReviewRefusalTests(_StoredCase):
    """F2: a refused review, from the stored claim and its refusal receipt only."""

    def setUp(self):
        super().setUp()
        # Every head here passed its remote test, so a refused review is re-run.
        patcher = patch.object(task_advance, '_remote_test_status',
                               return_value=('PASS', None, None))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _claim(self, **fields):
        return dict({'pr': 7, 'head_sha': HEAD, 'version': 1, 'state': 'UNKNOWN',
                     'failure_reason': 'VERDICT_NOT_JSON',
                     'reviewer_task': 'synthetic-reviewer'}, **fields)

    def _receipt(self, task_id, claim, **fields):
        directory = self.store.root.parent / 'review-refusals'
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / ('%s-%s-%s.json' % (task_id, claim['head_sha'], claim['version']))
        path.write_text(json.dumps(dict({
            'task_id': task_id, 'pr': claim['pr'], 'head': claim['head_sha'],
            'version': claim['version'], 'reviewer_task': claim['reviewer_task'],
            'not_a_verdict': True, 'failure_reason': claim['failure_reason'],
            'contract_digest': DIGEST}, **fields)), encoding='utf-8')
        os.chmod(path, 0o600)

    def _refused(self, *, receipt=True, receipt_fields=None, claim_fields=None, digest=DIGEST):
        """A Task whose one review claim was refused (UNKNOWN with a failure reason)."""
        claim = self._claim(**(claim_fields or {}))
        task_id = self._write(review_dispatch_claim=[claim],
                              task_binding={'contract_digest': digest})
        if receipt:
            self._receipt(task_id, claim, **(receipt_fields or {}))
        return task_id

    def _refusal(self, task_id):
        return {CODEX: [{'task_id': task_id, 'code': REFUSED}]}

    def test_a_refusal_whose_re_run_only_a_github_read_could_allow_needs_the_pm(self):
        # The receipt and the stored signals do not rule the re-run out, but task
        # advance needs a GitHub read to show that no verdict was posted. That
        # read is never made here, so the next step is undecidable from the records.
        task_id = self._refused()
        self.assertEqual(self._needed(), {CODEX: [
            {'task_id': task_id, 'code': 'TASK_DECISION_UNAVAILABLE'}]})

    def test_the_idle_note_is_refused_for_a_refusal_that_cannot_be_decided(self):
        task_id = self._refused()
        with self.assertRaises(LLMToolError) as raised:
            idle_route_notes.record(self.store, route=CODEX, kind='NO_ELIGIBLE_WORK',
                                    reason='Synthetic reason.')
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_PM_NEEDED')
        self.assertEqual(raised.exception.idle_note_tasks,
                         [{'task_id': task_id, 'code': 'TASK_DECISION_UNAVAILABLE'}])
        self.assertFalse((self.store.root / idle_route_notes.NOTES_NAME).exists())

    def test_a_re_run_that_is_positively_allowed_is_left_to_task_advance(self):
        # Only a re-run the check allows (its verdict read found none) is left to
        # task advance. The reminder's own reader never reads, so the allowance is
        # injected here; the Task is then not listed.
        self._refused()
        with patch.object(idle_route_reminder, '_stored_refusal_stop',
                          return_value=(2, None)):
            self.assertEqual(self._needed(), {})

    def test_a_refusal_without_a_receipt_needs_the_pm(self):
        self.assertEqual(self._needed(), {})
        task_id = self._refused(receipt=False)
        self.assertEqual(self._needed(), self._refusal(task_id))

    def test_a_refusal_that_was_already_re_run_needs_the_pm(self):
        for label, fields in (('rerun', {'rerun': {'version': 2}}),
                              ('automatic', {'automatic_rerun': True})):
            with self.subTest(label=label):
                task_id = self._refused(receipt_fields=fields)
                self.assertEqual(self._needed(), self._refusal(task_id))
                os.unlink(self.store.root / (task_id + '.json'))

    def test_a_refusal_bound_to_another_contract_needs_the_pm(self):
        task_id = self._refused(digest='a' * 64)
        self.assertEqual(self._needed(), self._refusal(task_id))

    def test_a_refusal_whose_reviewer_may_still_run_needs_the_pm(self):
        task_id = self._refused(claim_fields={'native_session_id': 'synthetic-session'})
        self.assertEqual(self._needed(), self._refusal(task_id))

    def test_a_second_claim_on_the_head_is_an_unusable_review(self):
        older = self._claim(version=1)
        newer = self._claim(version=2)
        task_id = self._write(review_dispatch_claim=[older, newer],
                              task_binding={'contract_digest': DIGEST})
        self.assertEqual(self._needed(), {CODEX: [
            {'task_id': task_id, 'code': 'REVIEW_UNUSABLE_STOPPED'}]})

    def test_a_second_claim_whose_re_run_only_a_github_read_could_allow_needs_the_pm(self):
        older = self._claim(version=1)
        newer = self._claim(version=2)
        task_id = self._write(review_dispatch_claim=[older, newer],
                              task_binding={'contract_digest': DIGEST})
        self._receipt(task_id, newer)
        self.assertEqual(self._needed(), {CODEX: [
            {'task_id': task_id, 'code': 'REVIEW_UNUSABLE_STOPPED'}]})

    def test_a_second_claim_with_a_positively_allowed_re_run_is_left_to_task_advance(self):
        older = self._claim(version=1)
        newer = self._claim(version=2)
        self._write(review_dispatch_claim=[older, newer],
                    task_binding={'contract_digest': DIGEST})
        with patch.object(idle_route_reminder, '_stored_refusal_stop',
                          return_value=(3, None)):
            self.assertEqual(self._needed(), {})

    def test_a_second_claim_with_a_re_run_already_done_needs_the_pm(self):
        older = self._claim(version=1)
        newer = self._claim(version=2)
        task_id = self._write(review_dispatch_claim=[older, newer],
                              task_binding={'contract_digest': DIGEST})
        self._receipt(task_id, newer, rerun={'version': 3})
        self.assertEqual(self._needed(), {CODEX: [
            {'task_id': task_id, 'code': 'REVIEW_UNUSABLE_STOPPED'}]})

    def test_a_second_claim_bound_to_another_contract_needs_the_pm(self):
        older = self._claim(version=1)
        newer = self._claim(version=2)
        task_id = self._write(review_dispatch_claim=[older, newer],
                              task_binding={'contract_digest': 'a' * 64})
        self._receipt(task_id, newer)
        self.assertEqual(self._needed(), {CODEX: [
            {'task_id': task_id, 'code': 'REVIEW_UNUSABLE_STOPPED'}]})

    def test_a_completed_review_fail_without_a_code_finding_needs_the_pm(self):
        task_id = self._write(
            review_dispatch_claim=[{'pr': 7, 'head_sha': HEAD, 'version': 1,
                                    'state': 'COMPLETED'}],
            completion_events=[{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                                'outcome': 'REVIEW_FAIL', 'findings_count': 0}])
        self.assertEqual(self._needed(), {CODEX: [
            {'task_id': task_id, 'code': 'REVIEW_NO_CODE_FINDING'}]})

    def test_the_idle_note_is_refused_for_a_review_fail_without_a_code_finding(self):
        task_id = self._write(
            review_dispatch_claim=[{'pr': 7, 'head_sha': HEAD, 'version': 1,
                                    'state': 'COMPLETED'}],
            completion_events=[{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                                'outcome': 'REVIEW_FAIL', 'findings_count': 0}])
        with self.assertRaises(LLMToolError) as raised:
            idle_route_notes.record(self.store, route=CODEX, kind='NO_ELIGIBLE_WORK',
                                    reason='Synthetic reason.')
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_PM_NEEDED')
        self.assertEqual(raised.exception.idle_note_tasks,
                         [{'task_id': task_id, 'code': 'REVIEW_NO_CODE_FINDING'}])
        self.assertFalse((self.store.root / idle_route_notes.NOTES_NAME).exists())

    def test_no_github_read_is_made_and_nothing_is_written(self):
        self._refused(receipt=False)
        before = self._snapshot()
        with patch.object(task_advance, '_review_refusal_rerun',
                          wraps=task_advance._review_refusal_rerun) as check:
            self.assertEqual(len(self._needed()[CODEX]), 1)
        github_get = check.call_args.args[5]
        with self.assertRaises(OSError):
            github_get('issues/7/comments?per_page=100')
        self.assertEqual(self._snapshot(), before)

    def test_the_idle_note_is_refused_for_such_a_refusal(self):
        task_id = self._refused(receipt=False)
        with self.assertRaises(LLMToolError) as raised:
            idle_route_notes.record(self.store, route=CODEX, kind='NO_ELIGIBLE_WORK',
                                    reason='Synthetic reason.')
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_PM_NEEDED')
        self.assertEqual(raised.exception.idle_note_tasks,
                         [{'task_id': task_id, 'code': REFUSED}])
        self.assertFalse((self.store.root / idle_route_notes.NOTES_NAME).exists())


if __name__ == '__main__':
    unittest.main()
