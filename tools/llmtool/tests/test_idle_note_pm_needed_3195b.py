"""#3195 child B: ``task idle-note`` refuses while the route holds a PM-needed Task.

A route that the child A reading (``idle_route_reminder.pm_needed``) lists with
one or more Tasks is not idle by choice, so no note is recorded for it. The
refusal carries one fixed code and each Task ID with its step code. A reading
that cannot be made is refused with a distinct code. Unattributed Tasks never
block a route. Every other note rule is unchanged.

Offline only, on the isolated TaskStore fixture of test_idle_route_reminder.
Synthetic Task records only; no credential-shaped strings are used. The
reading and the step function are replaced only where a test needs a state a
real store cannot produce.
"""

import json
import os
import unittest
import uuid
from argparse import Namespace
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from llmtool import idle_route_notes, idle_route_reminder
from llmtool.errors import LLMToolError
import test_idle_route_reminder as fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


CODEX = 'codex-developer'
GATEWAY = 'gw-agent'
HEAD = 'a' * 40
PM_NEEDED = 'IDLE_NOTE_PM_NEEDED'
PM_NEEDED_UNREADABLE = 'IDLE_NOTE_PM_NEEDED_UNREADABLE'
ATTENTION = 'DEVELOPER_ATTENTION'
REVIEW_RESULT = 'RECORD_REVIEW_RESULT'


class _Case(fixture._Case):
    def setUp(self):
        super().setUp()
        self.clock = [fixture._now()]
        item = patch.object(idle_route_notes, '_now', side_effect=lambda: self.clock[0])
        item.start()
        self.addCleanup(item.stop)

    def _path(self):
        return self.store.root / idle_route_notes.NOTES_NAME

    def _note(self, route=CODEX, kind='NO_ELIGIBLE_WORK', reason='Synthetic reason.'):
        return idle_route_notes.record(self.store, route=route, kind=kind, reason=reason)

    def _files(self):
        return {name: (self.store.root / name).read_bytes()
                for name in sorted(os.listdir(self.store.root))
                if (self.store.root / name).is_file()}

    def _refusal(self, **call):
        """The refusal of a note, with the store checked to be exactly as before."""
        before = self._files()
        with self.assertRaises(idle_route_notes.IdleNoteRefused) as raised:
            self._note(**call)
        self.assertEqual(self._files(), before)
        self.assertFalse(self._path().exists())
        return raised.exception

    def _ended(self, profile, *, error_code='CODEX_UNAVAILABLE'):
        """A Task whose Developer run ended without a result: the PM must decide."""
        task_id, developer = self._pending_task(profile, session=self.other_session)
        self._end(task_id, self._dispatch(task_id, developer), error_code)
        return task_id

    def _write_record(self, record):
        path = self.store.root / (record['task_id'] + '.json')
        path.write_text(json.dumps(record), encoding='utf-8')
        os.chmod(path, 0o600)
        return path

    def _answered(self, **changes):
        """A synthetic record of a finished, identified Codex run; its PR is not published."""
        record = {
            'task_id': uuid.uuid4().hex, 'run_id': uuid.uuid4().hex,
            'developer': {'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED',
                          'assignment_id': uuid.uuid4().hex,
                          'created_at': '2026-11-01T00:00:00Z',
                          'read_paths': [], 'write_paths': []}}
        record.update(changes)
        self._write_record(record)
        return record['task_id']

    def _published(self, **changes):
        return self._answered(published_pr={'pr': 123, 'head_sha': HEAD}, **changes)


class RefusalTests(_Case):
    def test_a_route_with_a_pm_needed_task_is_refused_and_nothing_is_written(self):
        task_id = self._ended('codex')
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True),
                         {CODEX: [task_id]})
        refused = self._refusal()
        self.assertEqual(refused.idle_note_code, PM_NEEDED)
        self.assertEqual(refused.idle_note_tasks,
                         [{'task_id': task_id, 'step': ATTENTION}])
        self.assertIsInstance(refused, LLMToolError)

    def test_the_refusal_lists_each_task_with_its_own_step_code(self):
        first = self._ended('codex')
        reviewed = self._published(review_dispatch_claim=[
            {'pr': 123, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED'}])
        second = self._ended('codex')
        refused = self._refusal()
        self.assertEqual(refused.idle_note_code, PM_NEEDED)
        steps = {entry['task_id']: entry['step'] for entry in refused.idle_note_tasks}
        self.assertEqual(steps, {first: ATTENTION, second: ATTENTION,
                                 reviewed: REVIEW_RESULT})
        self.assertEqual([entry['task_id'] for entry in refused.idle_note_tasks],
                         sorted(steps))

    def test_the_step_comes_from_the_child_a_reading_and_no_second_list_is_kept(self):
        task_id = self._ended('codex')
        self.assertFalse(hasattr(idle_route_notes, 'AUTOMATIC_OR_RUNNING_STEPS'))
        with patch.object(idle_route_reminder, 'task_step', return_value='A_FUTURE_STEP'):
            refused = self._refusal()
        self.assertEqual(refused.idle_note_tasks,
                         [{'task_id': task_id, 'step': 'A_FUTURE_STEP'}])

    def test_a_step_that_cannot_be_read_is_named_record_unreadable(self):
        task_id = self._ended('codex')
        unreadable = idle_route_reminder.STEP_RECORD_UNREADABLE
        for broken in (RuntimeError('synthetic'), 7, None, 'not a fixed code', ''):
            with self.subTest(broken=broken):
                kind = {'side_effect': broken} if isinstance(broken, Exception) else {
                    'return_value': broken}
                with patch.object(idle_route_reminder, 'task_step', **kind):
                    refused = self._refusal()
                self.assertEqual(refused.idle_note_code, PM_NEEDED)
                self.assertEqual(refused.idle_note_tasks,
                                 [{'task_id': task_id, 'step': unreadable}])

    def test_the_command_prints_one_code_and_each_task_and_exits_1(self):
        task_id = self._ended('codex')
        out = StringIO()
        args = Namespace(route=CODEX, kind='NO_ELIGIBLE_WORK', reason='Synthetic reason.',
                         reference=None)
        self.assertEqual(idle_route_notes.run_idle_note(args, store=self.store, stdout=out), 1)
        self.assertEqual(json.loads(out.getvalue()), {
            'code': PM_NEEDED, 'tasks': [{'task_id': task_id, 'step': ATTENTION}]})
        self.assertFalse(self._path().exists())

    def test_a_refusal_with_no_task_list_prints_only_its_code(self):
        out = StringIO()
        args = Namespace(route='not-a-route', kind='NO_ELIGIBLE_WORK',
                         reason='Synthetic reason.', reference=None)
        self.assertEqual(idle_route_notes.run_idle_note(args, store=self.store, stdout=out), 1)
        self.assertEqual(json.loads(out.getvalue()), {'code': 'IDLE_NOTE_ROUTE_INVALID'})

    def test_a_task_of_another_route_does_not_block_this_route(self):
        gateway = self._ended('gw-agent', error_code='DEVELOPER_GW_AGENT_TIMEOUT')
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True),
                         {GATEWAY: [gateway]})
        self.assertEqual(self._note()['worker'], CODEX)


class UnreadableReadingTests(_Case):
    def test_a_reading_that_cannot_be_made_is_refused_with_its_own_code(self):
        with patch.object(idle_route_reminder, 'pm_needed', return_value=None):
            refused = self._refusal()
        self.assertEqual(refused.idle_note_code, PM_NEEDED_UNREADABLE)
        self.assertNotEqual(PM_NEEDED_UNREADABLE, PM_NEEDED)
        self.assertIsNone(refused.idle_note_tasks)

    def test_a_reading_that_raises_is_refused_with_the_same_code(self):
        with patch.object(idle_route_reminder, 'pm_needed',
                          side_effect=RuntimeError('synthetic')):
            self.assertEqual(self._refusal().idle_note_code, PM_NEEDED_UNREADABLE)

    def test_a_store_that_cannot_be_scanned_never_records_a_note(self):
        with patch.object(self.store, 'task_ids', side_effect=OSError('synthetic')):
            refused = self._refusal()
        self.assertIn(refused.idle_note_code, (PM_NEEDED_UNREADABLE, 'IDLE_NOTE_RUN_UNREADABLE'))

    def test_the_command_prints_the_unreadable_code_and_exits_1(self):
        out = StringIO()
        args = Namespace(route=CODEX, kind='NO_ELIGIBLE_WORK', reason='Synthetic reason.',
                         reference=None)
        with patch.object(idle_route_reminder, 'pm_needed', return_value=None):
            code = idle_route_notes.run_idle_note(args, store=self.store, stdout=out)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue()), {'code': PM_NEEDED_UNREADABLE})
        self.assertFalse(self._path().exists())


class UnattributedTests(_Case):
    def test_an_unattributed_task_does_not_block_a_route(self):
        bad = uuid.uuid4().hex
        with patch.object(idle_route_reminder, 'pm_needed',
                          return_value={idle_route_reminder.UNATTRIBUTED: [bad]}):
            recorded = self._note()
        self.assertEqual(recorded['worker'], CODEX)
        self.assertEqual(sorted(json.loads(self._path().read_text(encoding='utf-8'))['notes']),
                         [CODEX])

    def test_an_unattributed_task_does_not_hide_a_named_route_task(self):
        task_id = self._ended('codex')
        bad = uuid.uuid4().hex
        reading = {idle_route_reminder.UNATTRIBUTED: [bad], CODEX: [task_id]}
        with patch.object(idle_route_reminder, 'pm_needed', return_value=reading):
            refused = self._refusal()
        self.assertEqual(refused.idle_note_tasks, [{'task_id': task_id, 'step': ATTENTION}])

    def test_an_unreadable_record_file_keeps_its_earlier_refusal_and_stays_listed(self):
        # The route view already fails closed on an unreadable record; this change
        # leaves that refusal as it was and still lists the record as unattributed.
        bad = uuid.uuid4().hex
        os.chmod(self._write_record({'task_id': bad}), 0o644)
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True),
                         {idle_route_reminder.UNATTRIBUTED: [bad]})
        self.assertEqual(self._refusal().idle_note_code, 'IDLE_NOTE_RUN_UNREADABLE')
        self.assertEqual(self._read()['pm_needed'], [
            {'worker': idle_route_reminder.UNATTRIBUTED, 'task_ids': [bad]}])


class AutomaticTaskTests(_Case):
    def test_a_route_whose_tasks_are_all_automatic_records_the_note(self):
        publish = self._answered()
        remote = self._published()
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True), {})
        self.assertEqual(idle_route_reminder.task_step(
            json.loads((self.store.root / (publish + '.json')).read_text(encoding='utf-8')),
            lambda task_id: {}), 'PUBLISH')
        self.assertEqual(idle_route_reminder.task_step(
            json.loads((self.store.root / (remote + '.json')).read_text(encoding='utf-8')),
            lambda task_id: {}), 'RUN_REMOTE_TEST')
        recorded = self._note()
        self.assertEqual(recorded['worker'], CODEX)
        self.assertEqual(sorted(json.loads(self._path().read_text(encoding='utf-8'))['notes']),
                         [CODEX])

    def test_a_finished_task_does_not_block(self):
        self._answered(abandonment={'reason': 'Synthetic abandonment'})
        self._published(lineage={'state': 'CLOSED'})
        self.assertEqual(self._note()['worker'], CODEX)

    def test_a_running_task_keeps_the_existing_busy_refusal(self):
        task_id, developer = self._pending_task('codex', session=self.other_session)
        self._dispatch(task_id, developer)
        self._ended('codex')
        refused = self._refusal()
        self.assertEqual(refused.idle_note_code, 'IDLE_NOTE_ROUTE_NOT_IDLE')
        self.assertIsNone(refused.idle_note_tasks)

    def test_a_running_task_of_another_route_does_not_block(self):
        task_id, developer = self._pending_task('gw-agent', session=self.other_session)
        self._dispatch(task_id, developer)
        self.assertEqual(self._note()['worker'], CODEX)

    def test_closing_the_task_allows_the_note(self):
        task_id = self._ended('codex')
        self.assertEqual(self._refusal().idle_note_code, PM_NEEDED)
        self.store.abandon(task_id, pm_session_id='pm-' + self.other_session,
                           reason='Synthetic abandonment')
        self.assertEqual(self._note()['worker'], CODEX)


class UnchangedRuleTests(_Case):
    def test_the_note_is_valid_for_30_minutes_and_run_identity_still_binds_it(self):
        self._answered()
        self._note()
        self.clock[0] += timedelta(minutes=29, seconds=59)
        (shown,) = idle_route_notes.pending(self.store, rescan=True)[1]
        self.assertIs(shown['valid'], True)
        self.clock[0] += timedelta(seconds=1)
        (shown,) = idle_route_notes.pending(self.store, rescan=True)[1]
        self.assertIs(shown['valid'], False)
        # A newer finished run invalidates the note, as before.
        self._note()
        self.assertIs(idle_route_notes.pending(self.store, rescan=True)[1][0]['valid'], True)
        self._answered()
        self.assertIs(idle_route_notes.pending(self.store, rescan=True)[1][0]['valid'], False)

    def test_the_note_validation_refusals_come_before_the_pm_needed_reading(self):
        self._ended('codex')
        calls = []
        original = idle_route_reminder.pm_needed

        def watch(*args, **kwargs):
            calls.append(args)
            return original(*args, **kwargs)

        with patch.object(idle_route_reminder, 'pm_needed', side_effect=watch):
            for call, code in (({'route': 'not-a-route'}, 'IDLE_NOTE_ROUTE_INVALID'),
                               ({'kind': 'ANY_REASON'}, 'IDLE_NOTE_KIND_INVALID'),
                               ({'reason': ''}, 'IDLE_NOTE_REASON_INVALID')):
                with self.subTest(code=code):
                    self.assertEqual(self._refusal(**call).idle_note_code, code)
        self.assertEqual(calls, [])

    def test_a_route_that_is_not_idle_keeps_its_not_idle_refusal(self):
        self._ended('codex')
        self.policy = {'codex-developer': 'OWNER_PAUSED'}
        self.assertEqual(self._refusal().idle_note_code, 'IDLE_NOTE_ROUTE_NOT_IDLE')

    def test_a_route_with_no_pm_needed_task_records_exactly_as_before(self):
        recorded = self._note(kind='WAITING_DEPENDENCY', reason='Synthetic waiting reason.')
        self.assertEqual(recorded, {
            'worker': CODEX, 'kind': 'WAITING_DEPENDENCY',
            'reason': 'Synthetic waiting reason.', 'reference': None,
            'noted_at': fixture._stamp(self.clock[0])})
        stored = json.loads(self._path().read_text(encoding='utf-8'))
        self.assertEqual(stored['notes'][CODEX]['run'], None)
        self.assertEqual(stored['reminders'], {})


if __name__ == '__main__':
    unittest.main()
