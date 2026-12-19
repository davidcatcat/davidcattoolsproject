"""#3195 child B: ``task idle-note`` refuses a route that holds a PM-needed Task.

The note would record a false idle-by-choice reason on the board while the
route holds a Task that the child A reading (idle_route_reminder.pm_needed)
reports as needing the PM. Offline only, on the isolated TaskStore fixture of
test_idle_route_notes: real Task records, the real decision function and a real
scan. Where a test replaces ``pm_needed`` or the step decision, it says why.
Synthetic test data only; no credential-shaped strings are used.
"""

import json
import os
import unittest
import uuid
from argparse import Namespace
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from llmtool import active_pm_inbox, idle_route_notes, idle_route_reminder, task_advance
from llmtool.errors import LLMToolError
import test_idle_route_notes as notes_fixture
import test_idle_route_reminder as fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


CODEX = 'codex-developer'
AGY = 'agy'
PM_NEEDED = 'IDLE_NOTE_PM_NEEDED'
PM_NEEDED_UNREADABLE = 'IDLE_NOTE_PM_NEEDED_UNREADABLE'
RUN_UNREADABLE = 'IDLE_NOTE_RUN_UNREADABLE'
NOT_IDLE = 'IDLE_NOTE_ROUTE_NOT_IDLE'
ATTENTION = 'DEVELOPER_ATTENTION'


class _Case(notes_fixture._NotesCase):
    def _needs_pm(self):
        """An ended Developer run of another PM's Task: next step DEVELOPER_ATTENTION."""
        task_id, developer = self._pending_task('codex', session=self.other_session)
        self._end(task_id, self._dispatch(task_id, developer))
        return task_id

    def _close(self, task_id):
        self.store.abandon(task_id, pm_session_id='pm-' + self.other_session,
                           reason='Synthetic abandonment')

    def _files(self):
        return sorted(os.listdir(self.store.root))

    def assertRefused(self, code, route=CODEX):
        """The note of ``route`` is refused with ``code`` and nothing is written."""
        self._view()
        before = self._files()
        with self.assertRaises(LLMToolError) as raised:
            self._note(route)
        self.assertEqual(raised.exception.idle_note_code, code)
        self.assertEqual(self._files(), before)
        self.assertFalse(self._path().exists())
        return raised.exception


class PmNeededRefusalTests(_Case):
    def test_a_route_with_a_pm_needed_task_is_refused_and_nothing_is_written(self):
        task_id = self._needs_pm()
        refused = self.assertRefused(PM_NEEDED)
        self.assertEqual(refused.tasks, [{'task_id': task_id, 'step': ATTENTION}])
        self.assertEqual(refused.unattributed, [])

    def test_every_pm_needed_task_of_the_route_is_listed_with_its_step(self):
        first, second = self._needs_pm(), self._needs_pm()
        refused = self.assertRefused(PM_NEEDED)
        self.assertEqual(refused.tasks, [{'task_id': task_id, 'step': ATTENTION}
                                         for task_id in sorted((first, second))])

    def test_the_step_is_the_one_the_child_a_reading_names(self):
        task_id = self._needs_pm()
        record = self.store.get(task_id)
        self.assertEqual(idle_route_reminder.task_step(record, self.store.get), ATTENTION)
        # A step code the reading names is listed as it is, listed or not.
        with patch.object(task_advance, 'decide', return_value='A_FUTURE_STEP'):
            refused = self.assertRefused(PM_NEEDED)
        self.assertEqual(refused.tasks, [{'task_id': task_id, 'step': 'A_FUTURE_STEP'}])

    def test_a_step_that_is_not_a_fixed_code_is_listed_as_unrecognized(self):
        task_id = self._needs_pm()
        # The decision is replaced: no stored record gives a missing next step.
        for step in (None, 7, 'not a code'):
            with self.subTest(step=step):
                with patch.object(task_advance, 'decide', return_value=step):
                    refused = self.assertRefused(PM_NEEDED)
                self.assertEqual(refused.tasks, [{'task_id': task_id,
                                                  'step': idle_route_notes.STEP_UNRECOGNIZED}])

    def test_a_task_that_cannot_be_judged_is_listed_as_unreadable(self):
        task_id = self._needs_pm()
        # The decision is replaced so that it raises, as a record of an odd shape would.
        with patch.object(task_advance, 'decide', side_effect=RuntimeError('synthetic')):
            refused = self.assertRefused(PM_NEEDED)
        self.assertEqual(refused.tasks, [{
            'task_id': task_id, 'step': idle_route_reminder.STEP_RECORD_UNREADABLE}])

    def test_the_refusal_is_the_same_for_a_busy_route(self):
        task_id = self._needs_pm()
        running, developer = self._pending_task('codex', session=self.other_session)
        self._dispatch(running, developer)
        refused = self.assertRefused(PM_NEEDED)
        self.assertEqual(refused.tasks, [{'task_id': task_id, 'step': ATTENTION}])

    def test_another_routes_pm_needed_task_does_not_block_this_route(self):
        self._needs_pm()
        self.assertEqual(self._note(AGY)['worker'], AGY)
        self.assertEqual(list(self._stored()['notes']), [AGY])

    def test_closing_the_task_lets_the_route_be_noted(self):
        task_id = self._needs_pm()
        self.assertRefused(PM_NEEDED)
        self._close(task_id)
        self.assertEqual(self._note()['worker'], CODEX)
        self.assertEqual(list(self._stored()['notes']), [CODEX])

    def test_invalid_input_is_still_refused_first_with_its_own_code(self):
        self._needs_pm()
        with self.assertRaises(LLMToolError) as raised:
            self._note(kind='SYNTHETIC_KIND')
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_KIND_INVALID')


class AutomaticOrRunningTests(_Case):
    def test_a_route_whose_task_has_an_automatic_next_step_records_the_note(self):
        # A responded run with no published PR: the next step is PUBLISH, which
        # llmtool takes by itself. The record holds only what the scan reads.
        path = self._raw_record({
            'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED',
            'assignment_id': uuid.uuid4().hex, 'created_at': '2026-11-01T00:00:00Z'})
        record = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(idle_route_reminder.task_step(record, self.store.get), 'PUBLISH')
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True), {})
        self.assertEqual(self._note()['worker'], CODEX)
        self.assertEqual(self._stored()['notes'][CODEX]['reason'], 'Synthetic reason.')

    def test_a_finished_task_records_the_note(self):
        self._finished_run()
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True), {})
        self.assertEqual(self._note()['worker'], CODEX)

    def test_a_route_whose_task_is_running_is_not_idle_and_not_pm_needed(self):
        task_id, developer = self._pending_task('codex', session=self.other_session)
        self._dispatch(task_id, developer)
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True), {})
        self.assertRefused(NOT_IDLE)

    def test_a_route_with_no_task_records_the_note(self):
        self.assertEqual(self._note()['worker'], CODEX)


class UnattributedTests(_Case):
    def test_an_unattributed_task_never_blocks_a_note(self):
        # A real unreadable record, nothing replaced: it is listed as unattributed
        # and the named route is still noted.
        loose = self._raw_record('not-an-object').stem
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True),
                         {idle_route_reminder.UNATTRIBUTED: [loose]})
        recorded = self._note()
        self.assertEqual(recorded['worker'], CODEX)
        self.assertEqual(list(self._stored()['notes']), [CODEX])
        self.assertEqual(self._note(AGY)['worker'], AGY)

    def test_an_unreadable_record_does_not_hide_the_route_state(self):
        # The route still has to be idle: a busy route is refused as not idle,
        # even while an unreadable record is in the store.
        self._raw_record('not-an-object')
        task_id, developer = self._pending_task('codex', session=self.other_session)
        self._dispatch(task_id, developer)
        self.assertRefused(NOT_IDLE)
        self.assertEqual(self._note(AGY)['worker'], AGY)

    def _finished_unreadable_state(self, profile):
        """A finished (abandoned) Task of ``profile`` whose Developer state is unknown.

        The route is readable, so the Task is attributed; the state is not, so the
        route view cannot summarize it, and being finished it is not PM-needed.
        """
        task_id = uuid.uuid4().hex
        path = self.store.root / (task_id + '.json')
        path.write_text(json.dumps({
            'task_id': task_id, 'abandonment': {'reason': 'Synthetic abandonment'},
            'developer': {'provider_profile': profile, 'state': 'SYNTHETIC_UNKNOWN_STATE'}}),
            encoding='utf-8')
        os.chmod(path, 0o600)
        return task_id

    def test_a_finished_task_of_the_route_with_an_unreadable_state_still_refuses(self):
        # F1 of PR #3307 v3: such a Task is in neither pm_needed nor the run
        # identities, so the named route keeps the run identity refusal.
        self._finished_unreadable_state('codex')
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True), {})
        self.assertRefused(RUN_UNREADABLE)
        # Another route is not held by it.
        self.assertEqual(self._note(AGY)['worker'], AGY)

    def test_a_finished_unreadable_task_of_another_route_does_not_refuse_this_route(self):
        self._finished_unreadable_state('agy')
        self.assertEqual(self._note()['worker'], CODEX)

    def test_the_refusal_still_shows_an_unattributed_task_apart_from_the_route(self):
        task_id = self._needs_pm()
        loose = self._raw_record('not-an-object').stem
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True), {
            idle_route_reminder.UNATTRIBUTED: [loose], CODEX: [task_id]})
        refused = self.assertRefused(PM_NEEDED)
        self.assertEqual(refused.tasks, [{'task_id': task_id, 'step': ATTENTION}])
        self.assertEqual(refused.unattributed, [{
            'task_id': loose, 'step': idle_route_reminder.STEP_RECORD_UNREADABLE}])
        # The inbox still shows both, as before.
        self.assertEqual(self._read()['pm_needed'], [
            {'worker': CODEX, 'task_ids': [task_id]},
            {'worker': idle_route_reminder.UNATTRIBUTED, 'task_ids': [loose]}])

    def test_another_route_is_not_given_the_pm_needed_refusal_by_these_tasks(self):
        self._needs_pm()
        self._raw_record('not-an-object')
        # The route that holds the PM-needed Task is still refused.
        self.assertRefused(PM_NEEDED)
        # Nothing of this route needs the PM, and the unreadable record is
        # unattributed, so this route is noted.
        self.assertEqual(self._note(AGY)['worker'], AGY)
        self.assertEqual(list(self._stored()['notes']), [AGY])


class UnreadableStoreTests(_Case):
    """F1 of PR #3288 v1: a real scan failure gives the PM-needed-unreadable code."""

    def test_a_store_whose_task_list_cannot_be_read_is_refused_with_its_own_code(self):
        self._needs_pm()
        with patch.object(self.store, 'task_ids', side_effect=OSError('synthetic')):
            self.assertRefused(PM_NEEDED_UNREADABLE)
            self.assertRefused(PM_NEEDED_UNREADABLE, AGY)
        # The failure is not kept: the next note is judged on a fresh scan.
        self.assertEqual(self._note(AGY)['worker'], AGY)

    def test_a_store_that_keeps_changing_is_refused_with_its_own_code(self):
        with patch.object(idle_route_reminder, '_unchanged', return_value=False):
            self.assertRefused(PM_NEEDED_UNREADABLE)

    def test_the_code_is_not_the_run_unreadable_code(self):
        with patch.object(self.store, 'task_ids', side_effect=OSError('synthetic')):
            with self.assertRaises(LLMToolError) as raised:
                self._note()
        self.assertEqual(raised.exception.idle_note_code, 'IDLE_NOTE_PM_NEEDED_UNREADABLE')
        self.assertNotEqual(raised.exception.idle_note_code, RUN_UNREADABLE)
        self.assertIsNone(raised.exception.tasks)

    def test_a_scan_that_raises_never_records_on_doubt(self):
        # ``pm_needed`` is replaced only to raise: the check must fail closed.
        with patch.object(idle_route_reminder, 'pm_needed', side_effect=RuntimeError('x')):
            self.assertRefused(PM_NEEDED_UNREADABLE)


class ExistingRulesTests(_Case):
    def test_the_note_is_valid_for_less_than_30_minutes(self):
        recorded = self._note(kind='WAITING_DEPENDENCY', reference='#12')
        self.assertEqual(recorded, {
            'worker': CODEX, 'kind': 'WAITING_DEPENDENCY', 'reason': 'Synthetic reason.',
            'reference': '#12', 'noted_at': fixture._stamp(self.clock[0])})
        self._advance(minutes=29, seconds=59)
        self.assertIs(self._shown()['valid'], True)
        self._advance(seconds=1)
        self.assertIs(self._shown()['valid'], False)

    def test_a_newer_finished_run_invalidates_the_note(self):
        self._note()
        self.assertIs(self._shown()['valid'], True)
        self._finished_run()
        self.assertIs(self._shown()['valid'], False)

    def test_a_route_that_is_not_idle_is_refused_as_before(self):
        # A quota failure never excuses the codex route (no quota layer is kept
        # for it), so the route is made not idle by an Owner policy pause.
        self.policy = {CODEX: 'OWNER_PAUSED'}
        self.assertRefused(NOT_IDLE)

    def test_a_run_without_an_identity_is_refused_as_before(self):
        self._raw_record({'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED'})
        self.assertRefused(RUN_UNREADABLE)

    def test_a_stale_run_still_refuses_the_note(self):
        task_id, developer = self._pending_task('codex')
        stale = dict(developer, created_at=fixture._stamp(self.clock[0] - timedelta(days=3)),
                     timeout_seconds=60)
        self._write_developer(task_id, stale)
        with patch.object(idle_route_reminder, '_now', side_effect=lambda: self.clock[0]):
            self.assertRefused(NOT_IDLE)


class CommandTests(_Case):
    def test_gone_tasks_are_named_and_still_need_the_pm(self):
        tasks = sorted([self._needs_pm(), self._needs_pm()])
        env = {'CLAUDE_CODE_SESSION_ID': self.session, 'CODEX_THREAD_ID': '', 'CODEX_HOME': ''}
        with patch.dict(os.environ, env), \
                patch('llmtool.pm_session_liveness._list_processes', return_value='1 init'):
            self.assertEqual(self._run()[1]['code'], PM_NEEDED)
            active_pm_inbox.claude_session_file(self.other_session, str(self.pm_cwd)).unlink()
            code, result = self._run()
        self.assertEqual(code, 0)
        self.assertEqual(result['ignored_task_ids'], tasks)
        self.assertIn(CODEX, self._stored()['notes'])
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True)[CODEX], tasks)

    def test_own_task_still_blocks_alongside_gone_tasks(self):
        gone = self._needs_pm()
        mine, developer = self._pending_task('codex', session=self.session)
        self._end(mine, self._dispatch(mine, developer))
        for native in (self.session, self.other_session):
            active_pm_inbox.claude_session_file(native, str(self.pm_cwd)).unlink()
        env = {'CLAUDE_CODE_SESSION_ID': self.session, 'CODEX_THREAD_ID': '', 'CODEX_HOME': ''}
        with patch.dict(os.environ, env), \
                patch('llmtool.pm_session_liveness._list_processes', return_value='1 init'):
            self.assertEqual(self._run(), (1, {
                'code': PM_NEEDED, 'ignored_task_ids': [gone],
                'tasks': [{'task_id': mine, 'step': ATTENTION}]}))
        self.assertFalse(self._path().exists())

    def _run(self, route=CODEX):
        out = StringIO()
        args = Namespace(route=route, kind='NO_ELIGIBLE_WORK', reason='Synthetic reason.',
                         reference=None)
        code = idle_route_notes.run_idle_note(args, store=self.store, stdout=out)
        return code, json.loads(out.getvalue())

    def test_the_command_prints_the_fixed_code_and_each_task_with_its_step(self):
        task_id = self._needs_pm()
        loose = self._raw_record('not-an-object').stem
        self.assertEqual(self._run(), (1, {
            'code': PM_NEEDED,
            'tasks': [{'task_id': task_id, 'step': ATTENTION}],
            'unattributed': [{'task_id': loose, 'step': 'RECORD_UNREADABLE'}]}))
        self.assertFalse(self._path().exists())

    def test_the_command_prints_only_the_task_list_when_nothing_is_unattributed(self):
        task_id = self._needs_pm()
        self.assertEqual(self._run(), (1, {
            'code': PM_NEEDED, 'tasks': [{'task_id': task_id, 'step': ATTENTION}]}))

    def test_the_command_prints_the_unreadable_code_alone(self):
        with patch.object(self.store, 'task_ids', side_effect=OSError('synthetic')):
            self.assertEqual(self._run(), (1, {
                'code': PM_NEEDED_UNREADABLE, 'cause': 'SCAN_IN_DOUBT'}))
        self.assertFalse(self._path().exists())

    def test_the_command_records_a_route_with_no_pm_needed_task(self):
        self._needs_pm()
        code, noted = self._run(AGY)
        self.assertEqual((code, noted['worker'], noted['kind']), (0, AGY, 'NO_ELIGIBLE_WORK'))


if __name__ == '__main__':
    unittest.main()
