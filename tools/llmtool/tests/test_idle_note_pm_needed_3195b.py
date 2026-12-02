"""#3195 child B: ``task idle-note`` refuses a route that holds a PM-needed Task.

A note states why an idle route has no work. While the route holds a Task that the
child A reading (``idle_route_reminder.pm_needed``) lists for it, that reason would
be false, so the note is refused and nothing is recorded.

Offline only, on the isolated TaskStore fixture of test_idle_route_reminder and the
note case of test_idle_route_notes. Synthetic Task records only; no
credential-shaped strings are used.
"""

import json
import os
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from llmtool import idle_route_notes, idle_route_reminder, task_advance
from llmtool.cli import main
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore
import test_idle_route_notes as notes
import test_idle_route_reminder as fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


CODEX = 'codex-developer'
PM_NEEDED = 'IDLE_NOTE_PM_NEEDED'
UNKNOWN = 'IDLE_NOTE_PM_NEEDED_UNKNOWN'
RUN_UNREADABLE = 'IDLE_NOTE_RUN_UNREADABLE'
NOT_IDLE = 'IDLE_NOTE_ROUTE_NOT_IDLE'


def _no_child(_task_id):
    raise LLMToolError('synthetic: no repair Task')


class _Case(notes._NotesCase):
    def _ended_task(self):
        """An ended Developer run nobody closed: another PM's Task that needs the PM."""
        task_id, developer = self._pending_task('codex', session=self.other_session)
        self._end(task_id, self._dispatch(task_id, developer))
        return task_id

    def _step(self, task_id):
        """The child A step of a stored Task, read by the child A function."""
        return idle_route_reminder.task_step(self.store.get(task_id), _no_child)

    def _refused(self, route=CODEX):
        with self.assertRaises(LLMToolError) as raised:
            self._note(route)
        return raised.exception

    def _files(self):
        return sorted(os.listdir(self.store.root))


class RefusalTests(_Case):
    def test_a_route_with_a_pm_needed_task_is_refused_and_nothing_is_written(self):
        task_id = self._ended_task()
        before = self._files()
        step = self._step(task_id)
        self.assertTrue(idle_route_reminder.step_needs_pm(step))
        refused = self._refused()
        self.assertEqual(refused.idle_note_code, PM_NEEDED)
        self.assertEqual(refused.idle_note_tasks, [{'task_id': task_id, 'step': step}])
        self.assertEqual(self._files(), before)
        self.assertFalse(self._path().exists())

    def test_each_pm_needed_task_is_listed_with_its_step_code(self):
        first, second = self._ended_task(), self._ended_task()
        with patch.object(task_advance, 'decide', return_value='A_SYNTHETIC_STEP'):
            refused = self._refused()
        self.assertEqual(refused.idle_note_code, PM_NEEDED)
        self.assertEqual(refused.idle_note_tasks, [
            {'task_id': task_id, 'step': 'A_SYNTHETIC_STEP'}
            for task_id in sorted((first, second))])
        self.assertFalse(self._path().exists())

    def test_a_step_code_of_an_unexpected_shape_is_listed_as_unreadable(self):
        task_id = self._ended_task()
        with patch.object(task_advance, 'decide', return_value='not a step code'):
            refused = self._refused()
        self.assertEqual(refused.idle_note_tasks, [
            {'task_id': task_id, 'step': idle_route_reminder.STEP_RECORD_UNREADABLE}])

    def test_a_task_that_cannot_be_read_again_is_listed_as_unreadable(self):
        task_id = self._ended_task()
        with patch.object(idle_route_reminder, 'pm_needed', return_value={CODEX: [task_id]}):
            with patch.object(task_advance, 'decide', side_effect=RuntimeError('synthetic')):
                refused = self._refused()
        self.assertEqual(refused.idle_note_tasks, [
            {'task_id': task_id, 'step': idle_route_reminder.STEP_RECORD_UNREADABLE}])

    def test_the_refusal_does_not_replace_an_earlier_note_of_the_route(self):
        self._note(reason='Synthetic first reason.')
        stored = self._path().read_bytes()
        self._ended_task()
        self.assertEqual(self._refused().idle_note_code, PM_NEEDED)
        self.assertEqual(self._path().read_bytes(), stored)

    def test_a_pm_needed_task_of_another_route_does_not_block_the_note(self):
        self._ended_task()
        # A running Task of a third route is not PM-needed either.
        self._pending_task('agy')
        self.assertEqual(self._note('claude-developer')['worker'], 'claude-developer')
        self.assertEqual(list(self._stored()['notes']), ['claude-developer'])


class RecordedTests(_Case):
    def test_a_route_whose_tasks_are_all_automatic_records_the_note(self):
        self._ended_task()
        for step in sorted(idle_route_reminder.AUTOMATIC_OR_RUNNING_STEPS):
            with self.subTest(step=step):
                # A new store instance: the scan of the last one is kept in memory.
                store = TaskStore(self.store.root)
                with patch.object(task_advance, 'decide', return_value=step):
                    recorded = idle_route_notes.record(
                        store, route=CODEX, kind='NO_ELIGIBLE_WORK',
                        reason='Synthetic reason.')
                self.assertEqual(recorded['worker'], CODEX)
                self.assertEqual(self._stored()['notes'][CODEX]['reason'],
                                 'Synthetic reason.')

    def test_a_route_whose_tasks_are_closed_records_the_note(self):
        self._finished_run()
        self.assertEqual(self._note()['worker'], CODEX)
        self.assertIn(CODEX, self._stored()['notes'])

    def test_a_route_with_no_task_records_the_note(self):
        self.assertEqual(self._note()['kind'], 'NO_ELIGIBLE_WORK')
        self.assertIn(CODEX, self._stored()['notes'])

    def test_a_running_task_holds_its_route_so_it_is_not_idle(self):
        self._pending_task('codex')
        self.assertEqual(self._refused().idle_note_code, NOT_IDLE)
        self.assertFalse(self._path().exists())


class DoubtTests(_Case):
    def test_a_pm_needed_reading_that_is_none_is_refused_and_nothing_is_written(self):
        with patch.object(idle_route_reminder, 'pm_needed', return_value=None):
            refused = self._refused()
        self.assertEqual(refused.idle_note_code, UNKNOWN)
        self.assertEqual(refused.idle_note_tasks, [])
        self.assertFalse(self._path().exists())

    def test_a_pm_needed_reading_that_raises_is_refused_and_nothing_is_written(self):
        with patch.object(idle_route_reminder, 'pm_needed',
                          side_effect=RuntimeError('synthetic')):
            refused = self._refused()
        self.assertEqual(refused.idle_note_code, UNKNOWN)
        self.assertFalse(self._path().exists())

    def test_a_store_that_cannot_be_scanned_never_records(self):
        with patch.object(self.store, 'task_ids', side_effect=OSError('synthetic')):
            refused = self._refused()
        self.assertEqual(refused.idle_note_code, RUN_UNREADABLE)
        self.assertFalse(self._path().exists())

    def test_the_two_refusals_have_distinct_fixed_codes(self):
        self.assertEqual(idle_route_notes.PM_NEEDED_REFUSED, PM_NEEDED)
        self.assertEqual(idle_route_notes.PM_NEEDED_UNKNOWN, UNKNOWN)
        self.assertNotEqual(PM_NEEDED, UNKNOWN)


class UnattributedTests(_Case):
    def test_an_unattributed_task_alone_does_not_block_the_note(self):
        unattributed = {idle_route_reminder.UNATTRIBUTED: ['f' * 32]}
        with patch.object(idle_route_reminder, 'pm_needed', return_value=unattributed):
            recorded = self._note()
        self.assertEqual(recorded['worker'], CODEX)
        self.assertIn(CODEX, self._stored()['notes'])

    def test_an_unattributed_task_is_not_listed_in_the_refusal_of_a_route(self):
        task_id = self._ended_task()
        step = self._step(task_id)
        found = {CODEX: [task_id], idle_route_reminder.UNATTRIBUTED: ['f' * 32]}
        with patch.object(idle_route_reminder, 'pm_needed', return_value=found):
            refused = self._refused()
        self.assertEqual(refused.idle_note_code, PM_NEEDED)
        self.assertEqual(refused.idle_note_tasks, [{'task_id': task_id, 'step': step}])

    def test_an_unreadable_record_file_keeps_its_earlier_refusal(self):
        bad = 'e' * 32
        path = self.store.root / (bad + '.json')
        path.write_text(json.dumps({'task_id': bad}), encoding='utf-8')
        os.chmod(path, 0o644)
        self.assertEqual(self._refused().idle_note_code, RUN_UNREADABLE)
        self.assertFalse(self._path().exists())
        # The inbox still shows it, under the unattributed key.
        inbox = self._read()
        self.assertEqual(inbox['pm_needed'], [
            {'worker': idle_route_reminder.UNATTRIBUTED, 'task_ids': [bad]}])


class ExistingRuleTests(_Case):
    def test_a_note_is_valid_for_less_than_30_minutes(self):
        self._note()
        self._advance(minutes=29, seconds=59)
        self.assertIs(self._shown()['valid'], True)
        self._advance(seconds=1)
        self.assertIs(self._shown()['valid'], False)

    def test_a_newer_finished_run_invalidates_the_note(self):
        self._note()
        self.assertIs(self._shown()['valid'], True)
        self._finished_run()
        self.assertIs(self._shown()['valid'], False)

    def test_a_note_is_bound_to_the_runs_finished_when_it_was_recorded(self):
        self._finished_run()
        recorded = self._note()
        self.assertIs(self._shown()['valid'], True)
        self.assertEqual(recorded['noted_at'], fixture._stamp(self.clock[0]))
        self.assertEqual(self._stored()['notes'][CODEX]['run'],
                         idle_route_reminder.observe_runs(self.store)[1][CODEX])

    def test_a_stale_run_keeps_its_route_from_being_noted(self):
        task_id = self._record_pm()
        developer = self._developer('codex')
        developer['timeout_seconds'] = 60
        developer['created_at'] = fixture._stamp(fixture._now() - timedelta(seconds=300))
        self._write_developer(task_id, developer)
        self.assertEqual(self._refused().idle_note_code, NOT_IDLE)
        self.assertFalse(self._path().exists())

    def test_an_invalid_route_kind_reason_and_reference_keep_their_codes(self):
        self._ended_task()
        for route, kind, reason, reference, code in (
                ('synthetic', 'NO_ELIGIBLE_WORK', 'Synthetic reason.', None,
                 'IDLE_NOTE_ROUTE_INVALID'),
                (CODEX, 'SYNTHETIC_KIND', 'Synthetic reason.', None,
                 'IDLE_NOTE_KIND_INVALID'),
                (CODEX, 'NO_ELIGIBLE_WORK', '', None, 'IDLE_NOTE_REASON_INVALID'),
                (CODEX, 'NO_ELIGIBLE_WORK', 'Synthetic reason.', '12',
                 'IDLE_NOTE_REFERENCE_INVALID')):
            with self.subTest(code=code):
                with self.assertRaises(LLMToolError) as raised:
                    idle_route_notes.record(self.store, route=route, kind=kind,
                                            reason=reason, reference=reference)
                self.assertEqual(raised.exception.idle_note_code, code)

    def test_a_reason_the_screen_refuses_keeps_its_code(self):
        self._ended_task()
        with patch.object(idle_route_notes, '_emitted_sensitive', return_value=True):
            refused = self._refused()
        self.assertEqual(refused.idle_note_code, 'IDLE_NOTE_REASON_SENSITIVE')


class CommandTests(_Case):
    def _run(self, route, store=None):
        out = StringIO()
        code = idle_route_notes.run_idle_note(
            Namespace(route=route, kind='NO_ELIGIBLE_WORK', reason='Synthetic reason.',
                      reference=None),
            store=self.store if store is None else store, stdout=out)
        return code, json.loads(out.getvalue())

    def test_the_command_prints_the_fixed_code_and_each_task_with_its_step(self):
        task_id = self._ended_task()
        code, result = self._run(CODEX)
        self.assertEqual(code, 1)
        self.assertEqual(result, {'code': PM_NEEDED, 'tasks': [
            {'task_id': task_id, 'step': self._step(task_id)}]})
        self.assertFalse(self._path().exists())

    def test_the_command_prints_the_unknown_code_without_tasks(self):
        with patch.object(idle_route_reminder, 'pm_needed', return_value=None):
            code, result = self._run(CODEX)
        self.assertEqual((code, result), (1, {'code': UNKNOWN}))

    def test_the_command_records_a_route_without_such_a_task(self):
        self._ended_task()
        code, result = self._run('claude-developer')
        self.assertEqual((code, result['worker']), (0, 'claude-developer'))

    def test_task_idle_note_is_wired_to_the_refusal(self):
        task_id = self._ended_task()
        out = StringIO()
        with patch.object(idle_route_notes, 'TaskStore', return_value=self.store):
            with redirect_stdout(out):
                code = main(['task', 'idle-note', '--route', CODEX, '--kind',
                             'NO_ELIGIBLE_WORK', '--reason', 'Synthetic reason.'])
        self.assertEqual(code, 1)
        result = json.loads(out.getvalue())
        self.assertEqual(result['code'], PM_NEEDED)
        self.assertEqual([item['task_id'] for item in result['tasks']], [task_id])


if __name__ == '__main__':
    unittest.main()
