"""#3195 child B: ``task idle-note`` refuses a route that holds a PM-needed Task.

Offline only, on the isolated TaskStore fixture of test_idle_route_reminder. The
Task records are synthetic. The PM-needed reading is the one of child A
(``idle_route_reminder.pm_needed`` and ``task_step``); no second step list is
kept in idle_route_notes. Synthetic test data only; no credential-shaped strings
are used.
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
AGY = 'agy'
HEAD = 'a' * 40
PR = 123
ATTENTION = 'DEVELOPER_ATTENTION'
REVIEW_RESULT = 'RECORD_REVIEW_RESULT'


class _Case(fixture._Case):
    def _ended(self, profile='codex'):
        """A Task of another PM whose run ended: its next step needs the PM."""
        task_id, developer = self._pending_task(profile, session=self.other_session)
        self._end(task_id, self._dispatch(task_id, developer))
        return task_id

    def _raw_task(self, state='DEVELOPER_RESPONDED', profile='codex', **fields):
        """A record the route scan can identify; its Developer answered, nothing published."""
        task_id = uuid.uuid4().hex
        record = {'task_id': task_id, 'run_id': '2' * 32, 'developer': {
            'provider_profile': profile, 'state': state, 'assignment_id': uuid.uuid4().hex,
            'created_at': '2026-11-01T00:00:00Z', 'read_paths': [], 'write_paths': []}}
        record.update(fields)
        path = self.store.root / (task_id + '.json')
        path.write_text(json.dumps(record), encoding='utf-8')
        os.chmod(path, 0o600)
        return task_id

    def _automatic(self, profile='codex'):
        """A Task whose next step is PUBLISH: llmtool takes it by itself."""
        task_id = self._raw_task(profile=profile)
        record = json.loads((self.store.root / (task_id + '.json')).read_text(encoding='utf-8'))
        self.assertEqual(idle_route_reminder.task_step(record, self._none), 'PUBLISH')
        return task_id

    def _review_pending(self, profile='codex'):
        """A Task whose next step is RECORD_REVIEW_RESULT: only the PM can take it."""
        return self._raw_task(
            profile=profile, published_pr={'pr': PR, 'head_sha': HEAD},
            review_dispatch_claim=[{'pr': PR, 'head_sha': HEAD, 'version': 1,
                                    'state': 'COMPLETED'}])

    @staticmethod
    def _none(_task_id):
        raise ValueError('no repair Task')

    def _note(self, route=CODEX, **changes):
        return idle_route_notes.record(self.store, **dict(
            {'route': route, 'kind': 'NO_ELIGIBLE_WORK', 'reason': 'Synthetic reason.'},
            **changes))

    def _path(self):
        return self.store.root / idle_route_notes.NOTES_NAME

    def _files(self):
        return sorted(os.listdir(self.store.root))

    def assertRefused(self, code, route=CODEX, **changes):
        before = self._files()
        with self.assertRaises(LLMToolError) as raised:
            self._note(route, **changes)
        self.assertEqual(raised.exception.idle_note_code, code)
        self.assertFalse(self._path().exists())
        self.assertEqual(self._files(), before)
        return raised.exception


class RefusalTests(_Case):
    def test_a_route_with_a_pm_needed_task_is_refused_and_nothing_is_written(self):
        task_id = self._ended()
        error = self.assertRefused(idle_route_notes.PM_NEEDED_TASKS)
        self.assertEqual(error.idle_note_tasks, [{'task_id': task_id, 'step': ATTENTION}])

    def test_the_refusal_lists_each_task_with_its_own_step_code(self):
        ended = self._ended()
        review = self._review_pending()
        also_ended = self._ended()
        self._automatic()
        error = self.assertRefused(idle_route_notes.PM_NEEDED_TASKS)
        self.assertEqual(error.idle_note_tasks, sorted((
            {'task_id': ended, 'step': ATTENTION},
            {'task_id': also_ended, 'step': ATTENTION},
            {'task_id': review, 'step': REVIEW_RESULT}), key=lambda item: item['task_id']))

    def test_a_task_whose_step_cannot_be_read_is_listed_as_unreadable(self):
        task_id = self._raw_task(review_repair_claims='not a list')
        error = self.assertRefused(idle_route_notes.PM_NEEDED_TASKS)
        self.assertEqual(error.idle_note_tasks, [
            {'task_id': task_id, 'step': idle_route_reminder.STEP_RECORD_UNREADABLE}])

    def test_the_step_codes_are_those_of_the_child_a_reading(self):
        task_id = self._review_pending()
        with patch.object(idle_route_reminder, 'task_step',
                          return_value='A_FUTURE_STEP') as step:
            steps = idle_route_notes._steps(self.store, [task_id])
        self.assertEqual(steps, [{'task_id': task_id, 'step': 'A_FUTURE_STEP'}])
        self.assertEqual(step.call_count, 1)
        # A value that is not a fixed step code is never echoed.
        with patch.object(idle_route_reminder, 'task_step', return_value='not a code!'):
            self.assertEqual(idle_route_notes._steps(self.store, [task_id]),
                             [{'task_id': task_id, 'step': 'STEP_UNKNOWN'}])

    def test_the_refusal_uses_the_child_a_functions_and_keeps_no_step_list(self):
        self._ended()
        with patch.object(idle_route_reminder, 'pm_needed',
                          wraps=idle_route_reminder.pm_needed) as needed:
            self.assertRefused(idle_route_notes.PM_NEEDED_TASKS)
        needed.assert_called_once_with(self.store)
        self.assertFalse(hasattr(idle_route_notes, 'AUTOMATIC_OR_RUNNING_STEPS'))

    def test_a_route_is_judged_by_its_own_tasks_only(self):
        self._ended('agy')
        self.assertRefused(idle_route_notes.PM_NEEDED_TASKS, route=AGY)
        self.assertEqual(self._note()['worker'], CODEX)
        self.assertEqual(list(json.loads(self._path().read_text(encoding='utf-8'))['notes']),
                         [CODEX])

    def test_an_abandoned_task_needs_nothing_and_the_note_is_recorded(self):
        task_id = self._ended()
        self.store.abandon(task_id, pm_session_id='pm-' + self.other_session,
                           reason='Synthetic abandonment')
        self.assertEqual(self._note()['worker'], CODEX)

    def test_a_route_whose_tasks_are_all_automatic_records_the_note(self):
        self._automatic()
        recorded = self._note()
        self.assertEqual((recorded['worker'], recorded['kind']), (CODEX, 'NO_ELIGIBLE_WORK'))
        self.assertTrue(self._path().exists())
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True), {})

    def test_a_route_with_a_running_task_is_busy_and_keeps_its_refusal_code(self):
        task_id, developer = self._pending_task('codex')
        self._dispatch(task_id, developer)
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True), {})
        self.assertRefused('IDLE_NOTE_ROUTE_NOT_IDLE')

    def test_a_task_that_cannot_be_read_keeps_the_existing_refusal(self):
        valid = self._ended()
        bad = uuid.uuid4().hex
        path = self.store.root / (bad + '.json')
        path.write_text(json.dumps({'task_id': bad}), encoding='utf-8')
        # A record file that is not owner-only cannot be read at all.
        os.chmod(path, 0o644)
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True), {
            idle_route_reminder.UNATTRIBUTED: [bad], CODEX: [valid]})
        self.assertRefused('IDLE_NOTE_RUN_UNREADABLE')
        self.assertEqual(
            self._read()['pm_needed'],
            [{'worker': CODEX, 'task_ids': [valid]},
             {'worker': idle_route_reminder.UNATTRIBUTED, 'task_ids': [bad]}])


class DoubtTests(_Case):
    def test_a_store_that_cannot_be_scanned_for_pm_needed_tasks_refuses(self):
        for label, change in (('no answer', {'return_value': None}),
                              ('error', {'side_effect': OSError('synthetic')})):
            with self.subTest(label=label), patch.object(
                    idle_route_reminder, 'pm_needed', **change):
                error = self.assertRefused(idle_route_notes.PM_NEEDED_UNREADABLE)
                self.assertIsNone(error.idle_note_tasks)

    def test_an_unattributed_record_never_blocks_a_named_route(self):
        bad = uuid.uuid4().hex
        with patch.object(idle_route_reminder, 'pm_needed',
                          return_value={idle_route_reminder.UNATTRIBUTED: [bad]}):
            recorded = self._note()
        self.assertEqual(recorded['worker'], CODEX)
        self.assertTrue(self._path().exists())

    def test_an_unattributed_record_does_not_hide_the_tasks_of_a_route(self):
        task_id = self._ended()
        needs = {idle_route_reminder.UNATTRIBUTED: [uuid.uuid4().hex], CODEX: [task_id]}
        with patch.object(idle_route_reminder, 'pm_needed', return_value=needs):
            with self.assertRaises(LLMToolError) as raised:
                self._note()
        self.assertEqual(raised.exception.idle_note_tasks,
                         [{'task_id': task_id, 'step': ATTENTION}])


class UnchangedRuleTests(_Case):
    def setUp(self):
        super().setUp()
        self.clock = [fixture._now()]
        item = patch.object(idle_route_notes, '_now', side_effect=lambda: self.clock[0])
        item.start()
        self.addCleanup(item.stop)

    def test_the_note_is_valid_for_less_than_30_minutes(self):
        self._automatic()
        self._note()
        (note,) = idle_route_notes.pending(self.store, rescan=True)[1]
        self.assertIs(note['valid'], True)
        self.clock[0] += timedelta(minutes=29, seconds=59)
        self.assertIs(idle_route_notes.pending(self.store, rescan=True)[1][0]['valid'], True)
        self.clock[0] += timedelta(seconds=1)
        self.assertIs(idle_route_notes.pending(self.store, rescan=True)[1][0]['valid'], False)

    def test_a_newer_run_invalidates_the_note(self):
        self._note()
        self._automatic()
        (note,) = idle_route_notes.pending(self.store, rescan=True)[1]
        self.assertIs(note['valid'], False)

    def test_the_input_rules_are_checked_before_the_tasks(self):
        self._ended()
        for field, value, code in (('kind', 'SYNTHETIC_KIND', 'IDLE_NOTE_KIND_INVALID'),
                                   ('reason', '', 'IDLE_NOTE_REASON_INVALID'),
                                   ('reference', '12', 'IDLE_NOTE_REFERENCE_INVALID')):
            with self.subTest(field=field):
                self.assertRefused(code, **{field: value})
        self.assertRefused('IDLE_NOTE_ROUTE_INVALID', route='synthetic')

    def test_a_reason_the_screen_refuses_is_still_not_stored(self):
        with patch.object(idle_route_notes, '_emitted_sensitive', return_value=True):
            self.assertRefused('IDLE_NOTE_REASON_SENSITIVE')

    def test_a_route_that_is_not_idle_keeps_its_refusal(self):
        self._ended()
        self.policy = {CODEX: 'OWNER_PAUSED'}
        self.assertRefused('IDLE_NOTE_ROUTE_NOT_IDLE')


class CommandTests(_Case):
    def _run(self, route=CODEX):
        out = StringIO()
        args = Namespace(route=route, kind='NO_ELIGIBLE_WORK', reason='Synthetic reason.',
                         reference=None)
        code = idle_route_notes.run_idle_note(args, store=self.store, stdout=out)
        return code, json.loads(out.getvalue())

    def test_the_command_prints_the_fixed_code_and_each_task_with_its_step(self):
        task_id = self._ended()
        code, result = self._run()
        self.assertEqual(code, 1)
        self.assertEqual(result, {'code': idle_route_notes.PM_NEEDED_TASKS,
                                  'tasks': [{'task_id': task_id, 'step': ATTENTION}]})
        self.assertFalse(self._path().exists())

    def test_the_command_prints_the_doubt_code_without_tasks(self):
        with patch.object(idle_route_reminder, 'pm_needed', return_value=None):
            code, result = self._run()
        self.assertEqual((code, result), (1, {'code': idle_route_notes.PM_NEEDED_UNREADABLE}))
        self.assertFalse(self._path().exists())

    def test_the_command_records_the_note_when_no_task_needs_the_pm(self):
        self._automatic()
        code, result = self._run()
        self.assertEqual((code, result['worker'], result['kind']),
                         (0, CODEX, 'NO_ELIGIBLE_WORK'))
        self.assertNotIn('tasks', result)

    def test_an_existing_refusal_prints_no_tasks(self):
        code, result = self._run(route='synthetic')
        self.assertEqual((code, result), (1, {'code': 'IDLE_NOTE_ROUTE_INVALID'}))


if __name__ == '__main__':
    unittest.main()
