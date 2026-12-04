"""Issue #3364 package A: the bounded backfill mode of the merge-closure command.

The backfill reads the local TaskStore, selects the merged Tasks of one PM
session that still have related Tasks to close, and runs the per-Task closure of
#3308 for each. The fixtures carry no secret-shaped text: only Task IDs, PR
numbers and SHAs.
"""

import argparse
import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_merge_closure_3308 as base
from llmtool import task_submission_cli as cli

PR = base.PR


class BackfillBase(base.MergeClosureBase):
    session = 'pm-merge-closure-3364'

    def merged_family(self, pr=PR, **extra):
        """A merged Task that continues a predecessor and claims one repair Task.

        The name differs from ``merged``, which ``family()`` of the #3308 base sets
        as an instance attribute.
        """
        pred = self.mk()
        repair = self.mk()
        task = self.mk(continues=pred['task_id'],
                       review_repair_claims=[base.repair_claim(repair['task_id'])],
                       merge_attempt=base.merged_attempt(pr), **extra)
        return task['task_id'], pred['task_id'], repair['task_id']

    def backfill(self, *, dry_run=False, max_tasks=None, pm_session=None):
        out = io.StringIO()
        args = SimpleNamespace(task_id=None, pm_session=pm_session or self.session,
                               backfill=True, dry_run=dry_run, max_tasks=max_tasks)
        code = cli.run_task_merge_closure(args, store=self.store, stdout=out)
        return code, json.loads(out.getvalue())

    def single(self, task_id, pm_session=None):
        out = io.StringIO()
        args = SimpleNamespace(task_id=task_id, pm_session=pm_session or self.session)
        code = cli.run_task_merge_closure(args, store=self.store, stdout=out)
        return code, json.loads(out.getvalue())

    def snapshot(self):
        return {task_id: self.store.get(task_id) for task_id in self.store.task_ids()}


class SelectionTests(BackfillBase):
    def test_marks_the_related_tasks_of_every_merged_task(self):
        first = self.merged_family(PR)
        second = self.merged_family(PR + 1)
        code, out = self.backfill()
        self.assertEqual(code, 0)
        self.assertEqual(out['visited'], 2)
        self.assertEqual(out['marked'], 4)
        self.assertEqual(out['unchanged'], 0)
        self.assertEqual(out['refusals'], {})
        self.assertFalse(out['max_reached'])
        for merged_id, pred_id, repair_id in (first, second):
            for related in (pred_id, repair_id):
                self.assertEqual(self.state(related), 'COMPLETED')
            self.assertEqual(self.marker(pred_id)['task_id'], merged_id)
            self.assertIsNone(self.marker(merged_id))

    def test_never_selects_a_task_the_single_command_refuses(self):
        # No merge proof.
        unproven = self.family()
        # Abandoned.
        abandoned, _, _ = self.merged_family(PR + 1)
        self.store.abandon(abandoned, pm_session_id=self.session, reason='abandoned in test')
        # Another PM session.
        foreign, foreign_pred, _ = self.merged_family(PR + 2, pm_session_id='pm-someone-else')
        # Merged, in the session, with nothing related.
        plain = self.mk(merge_attempt=base.merged_attempt(PR + 3))['task_id']
        before = self.snapshot()
        code, out = self.backfill()
        self.assertEqual((code, out['visited'], out['marked'], out['merged']), (0, 0, 0, []))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.single(unproven)[1], {'code': 'MERGE_CLOSURE_NOT_MERGED'})
        self.assertEqual(self.single(abandoned)[1], {'code': 'MERGE_CLOSURE_TASK_ABANDONED'})
        self.assertEqual(self.single(foreign)[1], {'code': 'MERGE_CLOSURE_PM_SESSION_DENIED'})
        self.assertEqual(self.single(plain)[1]['marked'], [])
        self.assertIsNone(self.marker(foreign_pred))

    def test_marker_alone_is_not_selected(self):
        self.mk(merged_into={'task_id': '1' * 32, 'pr': PR})
        before = self.snapshot()
        code, out = self.backfill()
        self.assertEqual((code, out['visited']), (0, 0))
        self.assertEqual(self.snapshot(), before)

    def test_task_whose_related_tasks_are_all_terminal_is_not_selected(self):
        merged_id, pred_id, repair_id = self.merged_family()
        self.store.abandon(pred_id, pm_session_id=self.session, reason='abandoned in test')
        self.store.mark_merged_into(repair_id, merged_task_id=merged_id, pr=PR)
        code, out = self.backfill()
        self.assertEqual((code, out['visited'], out['marked']), (0, 0, 0))

    def test_unrelated_tasks_stay_unchanged(self):
        self.merged_family()
        other = self.mk()
        before = self.store.get(other['task_id'])
        self.backfill()
        self.assertEqual(self.store.get(other['task_id']), before)
        self.assertEqual(self.state(other['task_id']), 'RUNNING')

    def test_a_second_run_marks_nothing(self):
        self.merged_family(PR)
        self.merged_family(PR + 1)
        first_code, first = self.backfill()
        self.assertEqual((first_code, first['marked']), (0, 4))
        stored = self.snapshot()
        code, second = self.backfill()
        self.assertEqual(code, 0)
        self.assertEqual((second['visited'], second['marked'], second['unchanged']), (0, 0, 0))
        self.assertEqual(second['merged'], [])
        self.assertEqual(self.snapshot(), stored)

    def test_rerun_after_a_failure_finishes_the_rest(self):
        merged_id, pred_id, repair_id = self.merged_family()
        self.store.failing = {repair_id}
        code, out = self.backfill()
        self.assertEqual(code, 1)
        self.assertEqual(out['refusals'], {'MERGE_CLOSURE_FAILED': 1})
        self.assertEqual((out['visited'], out['marked']), (1, 1))
        self.assertEqual(self.state(pred_id), 'COMPLETED')
        self.assertEqual(self.state(repair_id), 'RUNNING')
        self.store.failing = set()
        code, out = self.backfill()
        self.assertEqual((code, out['marked'], out['refusals']), (0, 1, {}))
        self.assertEqual(self.state(repair_id), 'COMPLETED')
        self.assertEqual(self.marker(repair_id), {'task_id': merged_id, 'pr': PR})

    def test_one_failing_merged_task_does_not_stop_the_others(self):
        _, _, bad_repair = self.merged_family(PR)
        _, good_pred, good_repair = self.merged_family(PR + 1)
        self.store.failing = {bad_repair}
        code, out = self.backfill()
        self.assertEqual(code, 1)
        self.assertEqual(out['visited'], 2)
        self.assertEqual(out['refusals'], {'MERGE_CLOSURE_FAILED': 1})
        for task_id in (good_pred, good_repair):
            self.assertEqual(self.state(task_id), 'COMPLETED')

    def test_unchanged_related_tasks_are_counted(self):
        merged_id, pred_id, repair_id = self.merged_family()
        # An abandoned related Task is never marked, so it is reported unchanged.
        self.store.abandon(pred_id, pm_session_id=self.session, reason='abandoned in test')
        code, out = self.backfill()
        self.assertEqual((code, out['visited'], out['marked'], out['unchanged']), (0, 1, 1, 1))
        self.assertEqual(out['merged'], [{'task_id': merged_id, 'pr': PR,
                                          'marked': [repair_id], 'unchanged': [pred_id]}])


class NonterminalLineageRelatedTests(BackfillBase):
    """A related Task that is nonterminal but not markable yet is still selected."""

    LINEAGE = {'replaces': [], 'reason': None, 'base_sha': None, 'recorded_at': base.STAMP}

    def parked_root(self, task_id):
        self.store.update(task_id, lineage=dict(
            self.LINEAGE, lineage_id=task_id, kind='root', parent=None, state='PARKED'))

    def open_child(self, task_id):
        root = self.mk()
        self.parked_root(root['task_id'])
        self.store.update(task_id, lineage=dict(
            self.LINEAGE, lineage_id=root['task_id'], kind='child',
            parent=root['task_id'], state='OPEN'))

    def only_predecessor(self):
        pred = self.mk()
        merged = self.mk(continues=pred['task_id'], merge_attempt=base.merged_attempt(PR))
        return merged['task_id'], pred['task_id']

    def check_reported_unchanged(self, merged_id, pred_id):
        before = self.snapshot()
        code, dry = self.backfill(dry_run=True)
        self.assertEqual((code, dry['visited'], dry['would_mark'], dry['unchanged']), (0, 1, 0, 1))
        self.assertEqual(dry['merged'], [{'task_id': merged_id, 'pr': PR,
                                          'would_mark': [], 'unchanged': [pred_id]}])
        self.assertEqual(self.snapshot(), before)
        code, out = self.backfill()
        self.assertEqual((code, out['visited'], out['marked'], out['unchanged']), (0, 1, 0, 1))
        self.assertEqual(out['refusals'], {})
        self.assertEqual(out['merged'], [{'task_id': merged_id, 'pr': PR,
                                          'marked': [], 'unchanged': [pred_id]}])
        self.assertEqual(self.snapshot(), before)
        self.assertIsNone(self.marker(pred_id))
        # A second run marks nothing.
        code, again = self.backfill()
        self.assertEqual((code, again['marked']), (0, 0))

    def test_parked_related_task_is_selected_and_reported_unchanged(self):
        merged_id, pred_id = self.only_predecessor()
        self.parked_root(pred_id)
        self.check_reported_unchanged(merged_id, pred_id)

    def test_open_related_task_is_selected_and_reported_unchanged(self):
        merged_id, pred_id = self.only_predecessor()
        self.open_child(pred_id)
        self.check_reported_unchanged(merged_id, pred_id)

    def test_nonterminal_related_task_counts_against_the_maximum(self):
        _, first_pred = self.only_predecessor()
        self.parked_root(first_pred)
        _, second_pred = self.only_predecessor()
        self.parked_root(second_pred)
        code, out = self.backfill(max_tasks=1)
        self.assertEqual((code, out['visited'], out['max_reached']), (0, 1, True))


class UnreadableRelatedTests(BackfillBase):
    """A related record that cannot be read is a refusal, never a silent skip."""

    def unreadable_predecessor(self, pr=PR):
        """A merged Task whose only related Task (its predecessor) cannot be read."""
        pred = self.mk()
        task = self.mk(continues=pred['task_id'], merge_attempt=base.merged_attempt(pr))
        return task['task_id'], pred['task_id']

    def unreadable(self, bad_ids):
        real_get = self.store.get

        def get(task_id, *args, **kwargs):
            if task_id in bad_ids:
                raise RuntimeError('unreadable in test')
            return real_get(task_id, *args, **kwargs)
        return patch.object(self.store, 'get', side_effect=get)

    def test_single_command_refuses_the_case(self):
        merged_id, pred_id = self.unreadable_predecessor()
        with self.unreadable({pred_id}):
            code, out = self.single(merged_id)
        self.assertEqual(code, 1)
        self.assertEqual(out['code'], 'MERGE_CLOSURE_FAILED')

    def test_backfill_counts_the_refusal_when_nothing_else_is_markable(self):
        merged_id, pred_id = self.unreadable_predecessor()
        with self.unreadable({pred_id}):
            code, out = self.backfill()
        self.assertEqual(code, 1)
        self.assertEqual(out['visited'], 1)
        self.assertEqual(out['refusals'], {'MERGE_CLOSURE_FAILED': 1})
        self.assertEqual((out['marked'], out['unchanged']), (0, 0))
        self.assertEqual([entry['task_id'] for entry in out['merged']], [merged_id])

    def test_backfill_matches_the_single_command_code(self):
        merged_id, pred_id = self.unreadable_predecessor()
        with self.unreadable({pred_id}):
            _, single = self.single(merged_id)
            _, out = self.backfill()
        self.assertEqual(out['refusals'], {single['code']: 1})

    def test_unreadable_repair_with_no_other_related_task_is_counted(self):
        repair = self.mk()
        task = self.mk(review_repair_claims=[base.repair_claim(repair['task_id'])],
                       merge_attempt=base.merged_attempt())
        with self.unreadable({repair['task_id']}):
            code, out = self.backfill()
            _, single = self.single(task['task_id'])
        self.assertEqual((code, out['visited'], out['refusals']),
                         (1, 1, {'MERGE_CLOSURE_FAILED': 1}))
        self.assertEqual(single['code'], 'MERGE_CLOSURE_FAILED')

    def test_other_merged_tasks_are_still_closed(self):
        _, pred_id = self.unreadable_predecessor(PR)
        _, good_pred, good_repair = self.merged_family(PR + 1)
        with self.unreadable({pred_id}):
            code, out = self.backfill()
        self.assertEqual(code, 1)
        self.assertEqual(out['visited'], 2)
        self.assertEqual(out['refusals'], {'MERGE_CLOSURE_FAILED': 1})
        for task_id in (good_pred, good_repair):
            self.assertEqual(self.state(task_id), 'COMPLETED')

    def test_dry_run_reports_the_refusal_and_writes_nothing(self):
        _, pred_id = self.unreadable_predecessor()
        before = self.snapshot()
        with self.unreadable({pred_id}), \
                patch.object(self.store, 'mark_merged_into',
                             side_effect=AssertionError('no write expected')):
            code, out = self.backfill(dry_run=True)
        self.assertEqual((code, out['visited'], out['would_mark']), (1, 1, 0))
        self.assertEqual(out['refusals'], {'MERGE_CLOSURE_FAILED': 1})
        self.assertEqual(self.snapshot(), before)

    def test_the_case_counts_against_the_maximum(self):
        _, first_pred = self.unreadable_predecessor(PR)
        _, second_pred = self.unreadable_predecessor(PR + 1)
        with self.unreadable({first_pred, second_pred}):
            code, out = self.backfill(max_tasks=1)
        self.assertEqual((code, out['visited'], out['max_reached']), (1, 1, True))


class DryRunTests(BackfillBase):
    def test_dry_run_lists_the_selection_and_writes_nothing(self):
        first = self.merged_family(PR)
        second = self.merged_family(PR + 1)
        before = self.snapshot()
        with patch.object(self.store, 'mark_merged_into',
                          side_effect=AssertionError('no write expected')), \
                patch.object(self.store, 'update', side_effect=AssertionError('no write')):
            code, out = self.backfill(dry_run=True)
        self.assertEqual(code, 0)
        self.assertTrue(out['dry_run'])
        self.assertEqual((out['visited'], out['marked'], out['would_mark']), (2, 0, 4))
        listed = {entry['task_id']: sorted(entry['would_mark']) for entry in out['merged']}
        self.assertEqual(listed, {first[0]: sorted(first[1:]), second[0]: sorted(second[1:])})
        self.assertEqual(self.snapshot(), before)
        # The real run afterwards marks exactly what the dry run listed.
        code, real = self.backfill()
        self.assertEqual((code, real['marked']), (0, 4))
        self.assertEqual({entry['task_id'] for entry in real['merged']}, set(listed))

    def test_dry_run_honours_the_maximum(self):
        for offset in range(3):
            self.merged_family(PR + offset)
        code, out = self.backfill(dry_run=True, max_tasks=2)
        self.assertEqual((code, out['visited'], out['max_reached']), (0, 2, True))


class MaximumTests(BackfillBase):
    def test_maximum_is_honoured_and_reported(self):
        families = [self.merged_family(PR + offset) for offset in range(3)]
        code, out = self.backfill(max_tasks=2)
        self.assertEqual(code, 0)
        self.assertEqual((out['visited'], out['max_tasks'], out['max_reached']), (2, 2, True))
        handled = {entry['task_id'] for entry in out['merged']}
        self.assertEqual(len(handled), 2)
        left = [family for family in families if family[0] not in handled]
        self.assertEqual(len(left), 1)
        self.assertEqual(self.state(left[0][1]), 'RUNNING')
        # The next run takes the rest and no longer reaches the maximum.
        code, again = self.backfill(max_tasks=2)
        self.assertEqual((code, again['visited'], again['max_reached']), (0, 1, False))
        self.assertEqual(self.state(left[0][1]), 'COMPLETED')

    def test_exactly_the_maximum_is_not_reported_as_reached(self):
        self.merged_family(PR)
        self.merged_family(PR + 1)
        code, out = self.backfill(max_tasks=2)
        self.assertEqual((code, out['visited'], out['max_reached']), (0, 2, False))

    def test_default_maximum_is_stated(self):
        code, out = self.backfill()
        self.assertEqual((code, out['max_tasks']), (0, cli.MERGE_CLOSURE_BACKFILL_MAX))

    def test_the_flag_only_lowers_the_maximum(self):
        merged_id, pred_id, _ = self.merged_family()
        before = self.snapshot()
        for bad in (0, -1, cli.MERGE_CLOSURE_BACKFILL_MAX + 1, True, '5'):
            with self.subTest(bad=bad):
                code, out = self.backfill(max_tasks=bad)
                self.assertEqual((code, out), (1, {'code': 'MERGE_CLOSURE_ARGS_INVALID'}))
        self.assertEqual(self.snapshot(), before)
        code, out = self.backfill(max_tasks=cli.MERGE_CLOSURE_BACKFILL_MAX)
        self.assertEqual((code, out['visited']), (0, 1))


class NoGithubTests(BackfillBase):
    def test_no_github_call_and_no_fresh_source(self):
        self.merged_family()
        with patch.object(cli.subprocess, 'run', side_effect=AssertionError('no GitHub')), \
                patch.object(cli.subprocess, 'Popen', side_effect=AssertionError('no GitHub')):
            code, out = self.backfill()
        self.assertEqual((code, out['marked']), (0, 2))

    def test_action_table_is_unchanged(self):
        from llmtool.cli import TASK_ACTIONS
        self.assertEqual(TASK_ACTIONS['merge-closure'], ('run_task_merge_closure', False))
        self.assertEqual(list(TASK_ACTIONS), sorted(TASK_ACTIONS))
        self.assertFalse([name for name in TASK_ACTIONS if 'backfill' in name])


class ArgumentTests(BackfillBase):
    def parse(self, argv):
        parser = argparse.ArgumentParser()
        actions = parser.add_subparsers(dest='action')
        cli.add_task_submission_parsers(actions)
        return parser.parse_args(argv)

    def test_single_task_form_parses_as_before(self):
        args = self.parse(['merge-closure', 'f' * 32, '--pm-session', self.session])
        self.assertEqual((args.task_id, args.pm_session), ('f' * 32, self.session))
        self.assertEqual((args.backfill, args.dry_run, args.max_tasks), (False, False, None))
        with self.assertRaises(SystemExit), patch('sys.stderr', new_callable=io.StringIO):
            self.parse(['merge-closure', 'f' * 32])

    def test_backfill_form_parses(self):
        args = self.parse(['merge-closure', '--backfill', '--dry-run', '--max-tasks', '3',
                           '--pm-session', self.session])
        self.assertEqual((args.task_id, args.backfill, args.dry_run, args.max_tasks),
                         (None, True, True, 3))
        with self.assertRaises(SystemExit), patch('sys.stderr', new_callable=io.StringIO):
            self.parse(['merge-closure', '--backfill'])

    def test_backfill_with_a_task_id_is_refused_and_writes_nothing(self):
        merged_id, _, _ = self.merged_family()
        before = self.snapshot()
        out = io.StringIO()
        args = SimpleNamespace(task_id=merged_id, pm_session=self.session, backfill=True,
                               dry_run=False, max_tasks=None)
        code = cli.run_task_merge_closure(args, store=self.store, stdout=out)
        self.assertEqual((code, json.loads(out.getvalue())),
                         (1, {'code': 'MERGE_CLOSURE_ARGS_INVALID'}))
        self.assertEqual(self.snapshot(), before)

    def test_single_form_refuses_a_missing_id_and_backfill_only_flags(self):
        merged_id, _, _ = self.merged_family()
        before = self.snapshot()
        for fields in ({'task_id': None}, {'task_id': merged_id, 'dry_run': True},
                       {'task_id': merged_id, 'max_tasks': 2}):
            with self.subTest(fields=fields):
                out = io.StringIO()
                args = SimpleNamespace(**dict(
                    {'task_id': merged_id, 'pm_session': self.session, 'backfill': False,
                     'dry_run': False, 'max_tasks': None}, **fields))
                code = cli.run_task_merge_closure(args, store=self.store, stdout=out)
                self.assertEqual((code, json.loads(out.getvalue())),
                                 (1, {'code': 'MERGE_CLOSURE_ARGS_INVALID'}))
        self.assertEqual(self.snapshot(), before)

    def test_single_task_command_output_is_unchanged(self):
        merged_id, pred_id, repair_id = self.merged_family()
        code, out = self.single(merged_id)
        self.assertEqual(code, 0)
        self.assertEqual(sorted(out), ['marked', 'pr', 'task_id', 'unchanged'])
        self.assertEqual(sorted(out['marked']), sorted([pred_id, repair_id]))

    def test_backfill_by_another_session_selects_nothing(self):
        self.merged_family()
        before = self.snapshot()
        code, out = self.backfill(pm_session='pm-someone-else')
        self.assertEqual((code, out['visited'], out['marked']), (0, 0, 0))
        self.assertEqual(self.snapshot(), before)


if __name__ == '__main__':
    unittest.main()
