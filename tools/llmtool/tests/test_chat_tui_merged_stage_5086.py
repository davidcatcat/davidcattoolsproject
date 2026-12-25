"""#5086: the chat screen's stage says DONE for a merged Task, by task_status's merge rule."""

import unittest
from unittest import mock

from llmtool import chat_tui_status, task_status

TASK = 'a' * 32
OTHER = 'b' * 32
MERGE_EVENT = {'source': 'GITHUB', 'marker_type': 'merge', 'marker_status': 'MERGED'}
# (merge record fields, reason shown)
MERGES = (
    ({'completion_events': [MERGE_EVENT, {'source': 'REVIEWER'}]},
     'merged: GitHub merge event'),
    ({'merge_attempt': {'state': 'MERGED'}}, 'merged: merge attempt MERGED'),
    ({'merged_into': {'task_id': OTHER, 'pr': 12}},
     'merged: work went into Task ' + OTHER + ', PR #12'),
)
# What an unmerged Task's fields say, with the stage and reason stage() gives for them.
UNMERGED = (
    ({'completion': {'state': 'WAITING_PM'}}, ('WAITING_PM', 'completion WAITING_PM')),
    ({}, ('WAITING_EXECUTOR_EVIDENCE',
          'developer DEVELOPER_RESPONDED; no evidence recorded')),
    ({'developer': {'state': 'DEVELOPER_RESPONDED', 'blocked_reason': 'example'}},
     ('BLOCKED', 'Developer: example')),
    ({'review_repair_claims': [{'state': 'DISPATCHED'}]},
     ('REPAIRING', 'review repair claim DISPATCHED')),
)


def _record(*parts):
    record = {'task_id': TASK, 'state': 'PM_RESPONDED', 'request': 'Example task',
              'updated_at': '2026-01-02T00:00:00Z',
              'developer': {'state': 'DEVELOPER_RESPONDED'}}
    for part in parts:
        record.update(part)
    return record


class MergedStageTests(unittest.TestCase):
    def test_each_merge_record_is_done_whatever_the_older_fields_say(self):
        for merge, reason in MERGES:
            for older, _before in UNMERGED + (({'developer': None}, None),):
                with self.subTest(reason=reason, older=older):
                    record = _record(older, merge)
                    self.assertEqual(chat_tui_status.stage(record), ('DONE', reason))
                    self.assertEqual(task_status.derive_state(record), 'COMPLETED')
                    self.assertEqual(chat_tui_status.row(record)['stage'], 'DONE')
                    self.assertIn('Stage: DONE (' + reason + ')',
                                  chat_tui_status.summary_text(record))

    def test_abandoned_task_stays_abandoned_with_a_merge_record(self):
        for merge, reason in MERGES:
            with self.subTest(reason=reason):
                record = _record(merge, {'abandonment': {'reason': 'example'}})
                self.assertEqual(chat_tui_status.stage(record)[0], 'ABANDONED')
                self.assertEqual(task_status.derive_state(record), 'ABANDONED')

    def test_task_without_a_merge_record_keeps_stage_and_reason(self):
        # No merge record, a merge attempt that is only claimed, and odd shapes.
        for extra in ({}, {'merge_attempt': {'state': 'CLAIMED'}},
                      {'merge_attempt': ['MERGED'], 'completion_events': [None, 'MERGED'],
                       'merged_into': {'task_id': [], 'pr': '12'}},
                      {'completion_events': MERGE_EVENT,
                       'merged_into': {'task_id': TASK, 'pr': 12}}):
            for older, before in UNMERGED:
                with self.subTest(extra=extra, before=before):
                    self.assertEqual(chat_tui_status.stage(_record(older, extra)), before)

    def test_merged_task_is_not_running_work(self):
        repair = {'review_repair_claims': [{'state': 'DISPATCHED'}]}
        claimed = _record(repair, {'merge_attempt': {'state': 'CLAIMED'}})
        merged = [_record(repair, merge) for merge, _reason in MERGES]
        items = chat_tui_status.background_items(merged + [claimed])
        self.assertEqual([item['state'] for item in items], ['REPAIRING'])

    def test_both_modules_ask_the_one_merge_rule(self):
        with mock.patch.object(task_status, 'merge_record_kind',
                               return_value=task_status.MERGE_ATTEMPT):
            self.assertEqual(chat_tui_status.stage(_record())[0], 'DONE')
            self.assertEqual(task_status.derive_state(_record()), 'COMPLETED')

    def test_pr_state_row_names_only_a_github_merge_event(self):
        shown = ['GitHub merge 事件，completion_events' in
                 chat_tui_status.evidence_text(_record(merge), '12:34:56')
                 for merge, _reason in MERGES]
        self.assertEqual(shown, [True, False, False])


if __name__ == '__main__':
    unittest.main()
