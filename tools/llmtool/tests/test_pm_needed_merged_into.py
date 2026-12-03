"""#3424: a Task with a valid merged_into marker is finished for the PM-needed reading.

The Task store reads a valid marker (#3308, ``task_store.valid_merged_into``) as
COMPLETED. The idle-route reminder (#3195) must agree: such a Task is not
PM-needed and no longer makes ``task idle-note`` refuse. A malformed marker never
finishes a Task. Offline only; synthetic records (plain dicts) and the isolated
TaskStore fixture of test_idle_route_notes. Synthetic test data only; no
credential-shaped strings are used.
"""

import os
import unittest
from unittest.mock import patch

from llmtool import idle_route_reminder, task_advance
from llmtool.errors import LLMToolError
import test_idle_route_notes as notes_fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


TASK = '1' * 32
RUN = '2' * 32
MERGED = '4' * 32
HEAD = 'a' * 40
PR = 123
CODEX = 'codex-developer'
PM_NEEDED = 'IDLE_NOTE_PM_NEEDED'
ATTENTION = 'DEVELOPER_ATTENTION'


def _record(**changes):
    """A synthetic Task record whose Developer ended without a result (PM-needed)."""
    record = {
        'task_id': TASK, 'run_id': RUN,
        'developer': {'provider_profile': 'codex', 'state': 'DEVELOPER_UNAVAILABLE',
                      'read_paths': [], 'write_paths': []},
    }
    record.update(changes)
    return record


def _marker(**changes):
    return dict({'task_id': MERGED, 'pr': PR}, **changes)


def _no_child(task_id):
    raise KeyError(task_id)


class RecordTests(unittest.TestCase):
    def test_the_synthetic_record_is_pm_needed_without_a_marker(self):
        record = _record()
        self.assertTrue(idle_route_reminder.needs_pm(record, _no_child))
        self.assertEqual(idle_route_reminder.task_step(record, _no_child), ATTENTION)

    def test_a_valid_marker_makes_the_task_not_pm_needed(self):
        record = _record(merged_into=_marker())
        self.assertFalse(idle_route_reminder.needs_pm(record, _no_child))
        self.assertTrue(idle_route_reminder._is_finished(record))

    def test_a_valid_marker_finishes_a_task_whatever_its_next_step_would_be(self):
        # The decision is replaced to name each PM-needed step; the marker still wins.
        for step in ('RECORD_REVIEW_RESULT', 'NEEDS_ATTENTION', 'WAITING_OWNER',
                     'A_FUTURE_STEP', None):
            with self.subTest(step=step), patch.object(
                    task_advance, 'decide', return_value=step):
                bare = _record()
                self.assertTrue(idle_route_reminder.needs_pm(bare, _no_child))
                marked = _record(merged_into=_marker())
                self.assertFalse(idle_route_reminder.needs_pm(marked, _no_child))

    def test_a_record_review_result_task_with_a_valid_marker_is_not_pm_needed(self):
        claim = {'pr': PR, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED'}
        record = _record(
            developer={'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED'},
            published_pr={'pr': PR, 'head_sha': HEAD},
            review_dispatch_claim=[claim])
        self.assertEqual(idle_route_reminder.task_step(record, _no_child),
                         'RECORD_REVIEW_RESULT')
        self.assertTrue(idle_route_reminder.needs_pm(record, _no_child))
        record['merged_into'] = _marker()
        self.assertFalse(idle_route_reminder.needs_pm(record, _no_child))

    def test_a_malformed_marker_leaves_the_task_pm_needed(self):
        bad_markers = (
            {'task_id': MERGED},                                  # missing key
            {'pr': PR},                                           # missing key
            _marker(extra='x'),                                   # extra key
            {'merged_task_id': MERGED, 'pr': PR},                 # wrong key
            _marker(task_id=TASK),                                # the Task's own ID
            _marker(task_id='not-hex'),                           # bad ID
            _marker(task_id='A' * 32),                            # not lowercase hex
            _marker(task_id=MERGED[:-1]),                         # too short
            _marker(task_id=None),
            _marker(pr=0),                                        # out of range
            _marker(pr=-1),
            _marker(pr=10 ** 12),                                 # out of range
            _marker(pr='123'),                                    # wrong type
            _marker(pr=True),                                     # a bool is not a PR number
            _marker(pr=1.0),
            {}, [], 'marker', 7, True, [MERGED, PR],
        )
        for marker in bad_markers:
            with self.subTest(marker=marker):
                record = _record(merged_into=marker)
                self.assertTrue(idle_route_reminder.needs_pm(record, _no_child))
                self.assertFalse(idle_route_reminder._is_finished(record))

    def test_a_null_marker_is_no_marker(self):
        record = _record(merged_into=None)
        self.assertTrue(idle_route_reminder.needs_pm(record, _no_child))

    def test_a_marker_is_not_a_merge_event(self):
        # The marker finishes the Task for the reminder only; the merge-evidence
        # readers still see no merge.
        from llmtool import task_submission_cli

        record = _record(merged_into=_marker())
        self.assertIsNone(task_submission_cli.recorded_github_merge(record))

    def test_the_task_store_validity_rule_decides(self):
        from llmtool.task_store import valid_merged_into

        for marker in (_marker(), _marker(pr=1), _marker(task_id=TASK), _marker(pr=0),
                       {'task_id': MERGED}, None):
            with self.subTest(marker=marker):
                record = _record(merged_into=marker)
                self.assertEqual(
                    idle_route_reminder._is_finished(record),
                    bool(valid_merged_into(marker, task_id=TASK)))

    def test_the_existing_finished_cases_are_unchanged(self):
        for changes in ({'abandonment': {'reason': 'synthetic'}},
                        {'lineage': {'state': 'CLOSED'}}, {'lineage': {'state': 'DROPPED'}},
                        {'merge_attempt': {'state': 'MERGED', 'pr': PR}}):
            with self.subTest(changes=changes):
                self.assertFalse(idle_route_reminder.needs_pm(_record(**changes), _no_child))

    def test_a_stopped_lineage_is_still_pm_needed(self):
        record = _record(lineage={'state': 'STOPPED'})
        self.assertTrue(idle_route_reminder.needs_pm(record, _no_child))
        # A malformed marker next to it changes nothing.
        record = _record(lineage={'state': 'STOPPED'}, merged_into=_marker(task_id=TASK))
        self.assertTrue(idle_route_reminder.needs_pm(record, _no_child))

    def test_an_unfinished_task_without_a_marker_is_unchanged(self):
        # PUBLISH is automatic: a responded run with no published PR.
        record = _record(developer={'provider_profile': 'codex',
                                    'state': 'DEVELOPER_RESPONDED'})
        self.assertEqual(idle_route_reminder.task_step(record, _no_child), 'PUBLISH')
        self.assertFalse(idle_route_reminder.needs_pm(record, _no_child))


class StoreTests(notes_fixture._NotesCase):
    def _needs_pm(self):
        """An ended Developer run of another PM's Task: next step DEVELOPER_ATTENTION."""
        task_id, developer = self._pending_task('codex', session=self.other_session)
        self._end(task_id, self._dispatch(task_id, developer))
        return task_id

    def _files(self):
        return sorted(os.listdir(self.store.root))

    def _mark(self, task_id, pr=PR):
        return self.store.mark_merged_into(task_id, merged_task_id=MERGED, pr=pr)

    def test_the_scan_stops_reporting_a_task_once_it_carries_a_valid_marker(self):
        task_id = self._needs_pm()
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True),
                         {CODEX: [task_id]})
        self._mark(task_id)
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True), {})

    def test_a_malformed_marker_in_the_stored_record_is_still_reported(self):
        task_id = self._needs_pm()
        record = dict(self.store.get(task_id), merged_into=_marker(task_id=task_id))
        self.assertTrue(idle_route_reminder.needs_pm(record, self.store.get))
        self.assertEqual(idle_route_reminder.pm_needed(self.store, rescan=True),
                         {CODEX: [task_id]})

    def test_idle_note_is_refused_while_the_task_has_no_marker(self):
        self._needs_pm()
        self._view()
        before = self._files()
        with self.assertRaises(LLMToolError) as raised:
            self._note(CODEX)
        self.assertEqual(raised.exception.idle_note_code, PM_NEEDED)
        self.assertEqual(self._files(), before)

    def test_idle_note_is_accepted_once_the_only_pm_needed_task_carries_a_marker(self):
        task_id = self._needs_pm()
        self._mark(task_id)
        self._view()
        self.assertEqual(self._note(CODEX)['worker'], CODEX)
        self.assertEqual(list(self._stored()['notes']), [CODEX])

    def test_another_pm_needed_task_without_a_marker_still_refuses_the_note(self):
        marked, unmarked = self._needs_pm(), self._needs_pm()
        self._mark(marked)
        self._view()
        with self.assertRaises(LLMToolError) as raised:
            self._note(CODEX)
        self.assertEqual(raised.exception.idle_note_code, PM_NEEDED)
        self.assertEqual(raised.exception.tasks, [{'task_id': unmarked, 'step': ATTENTION}])

    def test_the_step_decision_is_not_consulted_for_a_marked_task(self):
        task_id = self._needs_pm()
        self._mark(task_id)
        record = self.store.get(task_id)
        # A decision that raises would make the Task PM-needed; it is never reached.
        with patch.object(task_advance, 'decide',
                          side_effect=AssertionError('finished Task')) as decide:
            self.assertFalse(idle_route_reminder.needs_pm(record, self.store.get))
        decide.assert_not_called()


if __name__ == '__main__':
    unittest.main()
