"""Issue #3308: after llmtool merges a Task's PR, the Tasks whose work went into it
read COMPLETED in derive_state (the merged_into marker); an abandonment and a
Task that was itself merged stay distinct.

The fixtures carry no secret-shaped text: only Task IDs, PR numbers and SHAs.
"""

import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import task_advance, task_status
from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore
from test_task_status import record

PR = 3308
HEAD = 'a' * 40
STAMP = '2026-01-02T03:04:05Z'


def merged_attempt(pr=PR):
    return {'pr': pr, 'head_sha': HEAD, 'state': 'MERGED', 'claimed_at': STAMP}


def published(pr):
    return {'pr': pr, 'head_sha': 'c' * 40, 'recorded_at': STAMP}


def repair_claim(repair_id, state='DISPATCHED'):
    return {'executor_task': 'repair-d6-one', 'pr': PR, 'head_sha': HEAD, 'version': 1,
            'attempt': 1, 'state': state, 'comment_id': None, 'packet_sha256': 'b' * 64,
            'claimed_at': STAMP, 'family': f'pr-{PR}', 'repair_task_id': repair_id}


class FailingStore(TaskStore):
    """A real store whose marker write refuses for the listed Task IDs."""

    def __init__(self, root):
        super().__init__(root)
        self.failing = set()

    def mark_merged_into(self, task_id, **kwargs):
        if task_id in self.failing:
            raise LLMToolError('TEST_MARK_REFUSED')
        return super().mark_merged_into(task_id, **kwargs)


class MergeClosureBase(unittest.TestCase):
    # Every fixture Task belongs to one PM session, as Tasks of one PM do.
    session = 'pm-merge-closure-3308'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.store = FailingStore(Path(self.root).resolve() / 'tasks')

    def mk(self, **extra):
        extra.setdefault('pm_session_id', self.session)
        if 'review_repair_claims' in extra:
            # The store accepts review_repair_claims on a schema 2 record only.
            extra = dict(extra, schema_version=2, developer=None, pm_assignment=None)
        return record(self.root, state='PM_PENDING', **extra)

    def state(self, task_id):
        return task_status.derive_state(self.store.get(task_id))

    def marker(self, task_id):
        return self.store.get(task_id).get('merged_into')

    def post_merge(self, merged_id, *, replay=False):
        """Run the post-merge path of one merged Task, as task advance does."""
        result = {'task_id': merged_id, 'step': 'MERGED', 'codes': [],
                  'result': {'pr': PR, 'head': HEAD}}
        return task_advance._lineage_after_merge(
            result, self.store, merged_id, self.store.get(merged_id),
            merged_now=not replay)

    def family(self, **merged_extra):
        """A merged Task M that continues P and claims repair Task R; U is unrelated."""
        self.pred = self.mk()
        self.repair = self.mk()
        self.other = self.mk()
        self.merged = self.mk(
            continues=self.pred['task_id'],
            review_repair_claims=[repair_claim(self.repair['task_id'])], **merged_extra)
        return self.merged['task_id']


class MarkingTests(MergeClosureBase):
    def test_forward_path_marks_repair_and_predecessor_only(self):
        merged_id = self.family()
        unrelated_before = self.store.get(self.other['task_id'])
        for item in (self.pred, self.repair):
            self.assertEqual(self.state(item['task_id']), 'RUNNING')
        result = self.post_merge(merged_id)
        self.assertEqual(result['codes'], [])
        self.assertNotIn('merge_closure', result)
        for item in (self.pred, self.repair):
            self.assertEqual(self.state(item['task_id']), 'COMPLETED')
            self.assertEqual(self.marker(item['task_id']),
                             {'task_id': merged_id, 'pr': PR})
        # The merged Task is not marked; the unrelated Task is byte-for-byte unchanged.
        self.assertIsNone(self.marker(merged_id))
        self.assertEqual(self.store.get(self.other['task_id']), unrelated_before)
        self.assertEqual(self.state(self.other['task_id']), 'RUNNING')

    def test_replay_path_marks_from_the_stored_merge_and_is_idempotent(self):
        merged_id = self.family(merge_attempt=merged_attempt())
        first = self.post_merge(merged_id, replay=True)
        self.assertEqual(first['codes'], [])
        for item in (self.pred, self.repair):
            self.assertEqual(self.state(item['task_id']), 'COMPLETED')
        stored = {item['task_id']: self.store.get(item['task_id'])
                  for item in (self.pred, self.repair)}
        second = self.post_merge(merged_id, replay=True)
        self.assertEqual(second['codes'], [])
        for task_id, before in stored.items():
            self.assertEqual(self.store.get(task_id), before)

    def test_github_merge_event_path_marks_from_a_record_read_before_the_event(self):
        # advance reads the record, then verifies and stores the GitHub merge event;
        # the record it holds has no merge proof, so the verified PR number rides along.
        merged_id = self.family()
        stale = self.store.get(merged_id)
        self.assertIsNone(cli.merged_pr_proof(stale))
        result = {'task_id': merged_id, 'step': 'CLOSED', 'result': None,
                  'next': 'CLOSED', 'codes': []}
        out = task_advance._lineage_after_merge(
            result, self.store, merged_id, stale, merged_pr=PR)
        self.assertEqual(out['codes'], [])
        self.assertIsNone(out['result'])
        for item in (self.pred, self.repair):
            self.assertEqual(self.state(item['task_id']), 'COMPLETED')
            self.assertEqual(self.marker(item['task_id']), {'task_id': merged_id, 'pr': PR})
        self.assertEqual(self.state(self.other['task_id']), 'RUNNING')
        # Replaying the same event changes nothing.
        before = self.store.get(self.pred['task_id'])
        task_advance._lineage_after_merge(
            dict(result, codes=[]), self.store, merged_id, stale, merged_pr=PR)
        self.assertEqual(self.store.get(self.pred['task_id']), before)

    def test_event_path_failure_is_one_fixed_code(self):
        merged_id = self.family()
        self.store.failing = {self.pred['task_id']}
        result = {'task_id': merged_id, 'step': 'CLOSED', 'result': None,
                  'next': 'CLOSED', 'codes': []}
        out = task_advance._lineage_after_merge(
            result, self.store, merged_id, self.store.get(merged_id), merged_pr=PR)
        self.assertEqual(out['step'], 'CLOSED')
        self.assertEqual(out['codes'], ['MERGE_CLOSURE_FAILED'])
        self.assertEqual(out['merge_closure'],
                         {'code': 'MERGE_CLOSURE_FAILED', 'cause': 'TEST_MARK_REFUSED'})
        self.assertEqual(self.state(self.repair['task_id']), 'COMPLETED')

    def test_invalid_merged_pr_marks_nothing(self):
        merged_id = self.family()
        for bad in (True, 0, '3308', 10 ** 8):
            with self.subTest(bad=bad):
                task_advance._lineage_after_merge(
                    {'task_id': merged_id, 'step': 'CLOSED', 'result': None, 'codes': []},
                    self.store, merged_id, self.store.get(merged_id), merged_pr=bad)
                self.assertIsNone(self.marker(self.pred['task_id']))

    def test_replay_without_merge_proof_marks_nothing(self):
        merged_id = self.family()
        self.post_merge(merged_id, replay=True)
        for item in (self.pred, self.repair):
            self.assertEqual(self.state(item['task_id']), 'RUNNING')
            self.assertIsNone(self.marker(item['task_id']))

    def test_predecessor_that_published_the_same_pr_is_marked(self):
        pred = self.mk(published_pr=published(PR))
        merged = self.mk(continues=pred['task_id'])
        self.post_merge(merged['task_id'])
        self.assertEqual(self.state(pred['task_id']), 'COMPLETED')

    def test_predecessor_with_its_own_open_pr_is_left_unchanged(self):
        earlier = self.mk()
        pred = self.mk(continues=earlier['task_id'], published_pr=published(111))
        repair = self.mk()
        merged = self.mk(continues=pred['task_id'],
                         review_repair_claims=[repair_claim(repair['task_id'])])
        pred_before = self.store.get(pred['task_id'])
        earlier_before = self.store.get(earlier['task_id'])
        self.post_merge(merged['task_id'])
        self.assertEqual(self.store.get(pred['task_id']), pred_before)
        # The chain stops at it, so the Task before it is not covered either.
        self.assertEqual(self.store.get(earlier['task_id']), earlier_before)
        self.assertEqual(self.state(pred['task_id']), 'RUNNING')
        # The merged Task's own repair Task is still marked.
        self.assertEqual(self.state(repair['task_id']), 'COMPLETED')

    def test_predecessor_repair_tasks_and_nested_repairs_are_marked(self):
        nested = self.mk()
        repair = self.mk(review_repair_claims=[repair_claim(nested['task_id'])])
        pred = self.mk(review_repair_claims=[repair_claim(repair['task_id'])])
        merged = self.mk(continues=pred['task_id'])
        self.post_merge(merged['task_id'])
        for item in (pred, repair, nested):
            self.assertEqual(self.state(item['task_id']), 'COMPLETED')

    def test_repair_task_with_its_own_merge_stays_distinct(self):
        repair = self.mk(merge_attempt=merged_attempt(PR + 1))
        merged = self.mk(review_repair_claims=[repair_claim(repair['task_id'])])
        before = self.store.get(repair['task_id'])
        self.post_merge(merged['task_id'])
        self.assertEqual(self.store.get(repair['task_id']), before)
        self.assertIsNone(self.marker(repair['task_id']))
        self.assertEqual(self.state(repair['task_id']), 'COMPLETED')

    def test_abandoned_related_task_stays_abandoned(self):
        merged_id = self.family()
        self.store.abandon(self.pred['task_id'],
                           pm_session_id=self.pred['pm_session_id'],
                           reason='abandoned in test')
        before = self.store.get(self.pred['task_id'])
        self.post_merge(merged_id)
        self.assertEqual(self.store.get(self.pred['task_id']), before)
        self.assertEqual(self.state(self.pred['task_id']), 'ABANDONED')
        self.assertEqual(self.state(self.repair['task_id']), 'COMPLETED')

    def test_a_missing_related_task_is_skipped_without_a_failure_code(self):
        merged = self.mk(review_repair_claims=[repair_claim('9' * 32)])
        result = self.post_merge(merged['task_id'])
        self.assertEqual(result['codes'], [])

    def test_task_without_related_tasks_reads_no_other_record(self):
        plain = self.mk()
        self.assertFalse(cli.merge_closure_due(self.store.get(plain['task_id'])))
        with patch.object(self.store, 'mark_merged_into',
                          side_effect=AssertionError('no write expected')):
            result = self.post_merge(plain['task_id'])
        self.assertEqual(result['codes'], [])

    def test_one_failing_record_never_hides_the_merge_or_the_others(self):
        merged_id = self.family()
        self.store.failing = {self.pred['task_id']}
        result = self.post_merge(merged_id)
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(result['result'], {'pr': PR, 'head': HEAD})
        self.assertEqual(result['codes'], ['MERGE_CLOSURE_FAILED'])
        self.assertEqual(result['merge_closure'],
                         {'code': 'MERGE_CLOSURE_FAILED', 'cause': 'TEST_MARK_REFUSED'})
        self.assertEqual(self.state(self.pred['task_id']), 'RUNNING')
        self.assertEqual(self.state(self.repair['task_id']), 'COMPLETED')
        # A later replay, with the failure gone, finishes the rest and reports clean.
        self.store.failing = set()
        again = self.post_merge(merged_id)
        self.assertEqual(again['codes'], [])
        self.assertEqual(self.state(self.pred['task_id']), 'COMPLETED')

    def test_unexpected_error_is_one_fixed_code(self):
        merged_id = self.family()
        with patch.object(cli, 'mark_merge_closure', side_effect=RuntimeError('boom')):
            result = self.post_merge(merged_id)
        self.assertEqual(result['codes'], ['MERGE_CLOSURE_FAILED'])
        self.assertEqual(result['merge_closure'],
                         {'code': 'MERGE_CLOSURE_FAILED', 'cause': 'UNKNOWN'})
        self.assertEqual(result['step'], 'MERGED')

    def test_failure_code_is_not_repeated(self):
        merged_id = self.family()
        self.store.failing = {self.pred['task_id']}
        result = {'step': 'MERGED', 'codes': ['MERGE_CLOSURE_FAILED'],
                  'result': {'pr': PR, 'head': HEAD}}
        task_advance._merge_closure_after_merge(
            result, self.store, merged_id, self.store.get(merged_id), merged_now=True)
        self.assertEqual(result['codes'], ['MERGE_CLOSURE_FAILED'])


class LineageRootTests(MergeClosureBase):
    LINEAGE = {'replaces': [], 'reason': None, 'base_sha': None, 'recorded_at': STAMP}

    def tree(self, *, second_child_open=False):
        root = self.mk()
        root_id = root['task_id']
        self.store.update(root_id, lineage=dict(
            self.LINEAGE, lineage_id=root_id, kind='root', parent=None, state='PARKED'))
        child_line = dict(self.LINEAGE, lineage_id=root_id, kind='child',
                          parent=root_id, state='OPEN')
        child = self.mk(merge_attempt=merged_attempt())
        self.store.update(child['task_id'], lineage=dict(child_line))
        sibling = None
        if second_child_open:
            sibling = self.mk()
            self.store.update(sibling['task_id'], lineage=dict(child_line))
        return root_id, child['task_id'], sibling

    def test_root_ended_by_the_lineage_close_is_marked(self):
        root_id, child_id, _ = self.tree()
        result = self.post_merge(child_id)
        self.assertEqual(result['codes'], [])
        self.assertEqual(result['lineage']['root']['state'], 'CLOSED')
        self.assertEqual(self.marker(root_id), {'task_id': child_id, 'pr': PR})
        self.assertEqual(self.state(root_id), 'COMPLETED')
        # The member closed by its own merge is not marked.
        self.assertIsNone(self.marker(child_id))

    def test_root_close_is_replayed_and_marked_once(self):
        root_id, child_id, _ = self.tree()
        self.post_merge(child_id)
        stored = self.store.get(root_id)
        again = self.post_merge(child_id, replay=True)
        self.assertEqual(again['codes'], [])
        self.assertEqual(self.store.get(root_id), stored)

    def test_root_stays_unmarked_while_another_member_is_open(self):
        root_id, child_id, sibling = self.tree(second_child_open=True)
        sibling_before = self.store.get(sibling['task_id'])
        self.post_merge(child_id)
        self.assertIsNone(self.marker(root_id))
        self.assertEqual(self.state(root_id), 'RUNNING')
        self.assertEqual(self.store.get(sibling['task_id']), sibling_before)


class StoreFieldTests(MergeClosureBase):
    def test_old_record_without_the_field_reads_as_before(self):
        value = self.mk()
        self.assertNotIn('merged_into', self.store.get(value['task_id']))
        self.assertEqual(task_status.derive_state(self.store.get(value['task_id'])), 'RUNNING')

    def test_derive_state_maps_the_marker_to_completed(self):
        value = self.mk(merged_into={'task_id': '1' * 32, 'pr': PR})
        self.assertEqual(task_status.derive_state(value), 'COMPLETED')
        listed = task_status.task_status(store=self.store)
        self.assertEqual({item['task_id']: item['state'] for item in listed['tasks']},
                         {value['task_id']: 'COMPLETED'})

    def test_abandonment_beats_the_marker(self):
        value = self.mk(merged_into={'task_id': '1' * 32, 'pr': PR})
        self.store.abandon(value['task_id'], pm_session_id=value['pm_session_id'],
                           reason='abandoned in test')
        self.assertEqual(self.state(value['task_id']), 'ABANDONED')

    def test_derive_state_ignores_a_malformed_marker(self):
        base = self.store.get(self.mk()['task_id'])
        for bad in (None, 'x', {}, {'task_id': '1' * 32}, {'task_id': 'z' * 32, 'pr': 1},
                    {'task_id': '1' * 32, 'pr': 0}, {'task_id': '1' * 32, 'pr': True},
                    {'task_id': base['task_id'], 'pr': 1}):
            with self.subTest(bad=bad):
                self.assertEqual(task_status.derive_state(dict(base, merged_into=bad)),
                                 'RUNNING')

    def malformed_values(self, own_id):
        return (None, 'x', 7, [], {}, {'task_id': '1' * 32},
                {'task_id': '1' * 32, 'pr': 1, 'extra': 1},
                {'task_id': 'z' * 32, 'pr': 1}, {'task_id': 'A' * 32, 'pr': 1},
                {'task_id': '1' * 31, 'pr': 1}, {'task_id': '1' * 32, 'pr': True},
                {'task_id': '1' * 32, 'pr': '5'}, {'task_id': '1' * 32, 'pr': 0},
                {'task_id': '1' * 32, 'pr': 10 ** 7}, {'task_id': own_id, 'pr': 1})

    def test_store_refuses_a_malformed_value_on_create_and_update(self):
        target = self.mk()
        for bad in self.malformed_values(target['task_id']):
            with self.subTest(bad=bad):
                with self.assertRaises(LLMToolError) as caught:
                    self.store.update(target['task_id'], merged_into=bad)
                self.assertEqual(caught.exception.task_store_error_code,
                                 'TASK_MERGED_INTO_INVALID')
        for bad in self.malformed_values(None)[:-1]:
            with self.subTest(create=bad):
                with self.assertRaises(LLMToolError):
                    self.mk(merged_into=bad)
        self.assertNotIn('merged_into', self.store.get(target['task_id']))

    def test_store_writes_the_marker_alone_and_once(self):
        target = self.mk()
        good = {'task_id': '1' * 32, 'pr': PR}
        with self.assertRaises(LLMToolError) as caught:
            self.store.update(target['task_id'], merged_into=good, state='PM_PENDING')
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_MERGED_INTO_INVALID')
        saved = self.store.mark_merged_into(target['task_id'], merged_task_id='1' * 32, pr=PR)
        self.assertEqual(saved['merged_into'], good)
        again = self.store.mark_merged_into(target['task_id'], merged_task_id='1' * 32, pr=PR)
        self.assertEqual(again['record_sha256'], saved['record_sha256'])
        with self.assertRaises(LLMToolError) as caught:
            self.store.mark_merged_into(target['task_id'], merged_task_id='2' * 32, pr=PR)
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_MERGED_INTO_CONFLICT')
        with self.assertRaises(LLMToolError) as caught:
            self.store.update(target['task_id'], merged_into={'task_id': '2' * 32, 'pr': PR})
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_MERGED_INTO_INVALID')

    def test_store_never_marks_an_abandoned_task(self):
        target = self.mk()
        self.store.abandon(target['task_id'], pm_session_id=target['pm_session_id'],
                           reason='abandoned in test')
        before = self.store.get(target['task_id'])
        saved = self.store.mark_merged_into(target['task_id'], merged_task_id='1' * 32, pr=PR)
        self.assertEqual(saved, before)
        self.assertNotIn('merged_into', self.store.get(target['task_id']))

    def test_marker_is_not_merge_evidence(self):
        value = self.mk(merged_into={'task_id': '1' * 32, 'pr': PR})
        self.assertIsNone(cli.merged_pr_proof(value))
        self.assertIsNone(cli.recorded_github_merge(value))


class MergeProofTests(unittest.TestCase):
    def test_merge_attempt_proves_its_pr(self):
        self.assertEqual(cli.merged_pr_proof({'merge_attempt': merged_attempt(41)}), 41)
        self.assertIsNone(cli.merged_pr_proof(
            {'merge_attempt': dict(merged_attempt(41), state='CLAIMED')}))
        self.assertIsNone(cli.merged_pr_proof({'merge_attempt': dict(merged_attempt(), pr=True)}))

    def test_github_merge_event_proves_its_pr(self):
        event = {'source': 'GITHUB', 'marker_type': 'merge', 'marker_status': 'MERGED',
                 'issue_number': 77, 'merge_sha': 'd' * 40}
        self.assertEqual(cli.merged_pr_proof({'completion_events': [event]}), 77)
        self.assertEqual(cli.merged_pr_proof(
            {'published_pr': published(77), 'completion_events': [event]}), 77)
        for change in ({'source': 'REVIEWER'}, {'marker_type': 'comment'},
                       {'marker_status': 'CLOSED'}, {'issue_number': 'x'},
                       {'issue_number': True}):
            with self.subTest(change=change):
                self.assertIsNone(cli.merged_pr_proof(
                    {'completion_events': [dict(event, **change)]}))

    def test_no_proof_is_none(self):
        for value in (None, {}, {'merge_attempt': None}, {'completion_events': 'x'}):
            with self.subTest(value=value):
                self.assertIsNone(cli.merged_pr_proof(value))


class MergeClosureCommandTests(MergeClosureBase):
    def run_command(self, task_id, pm_session=None):
        out = io.StringIO()
        args = SimpleNamespace(task_id=task_id, pm_session=pm_session or self.session)
        code = cli.run_task_merge_closure(args, store=self.store, stdout=out)
        return code, json.loads(out.getvalue())

    def test_marks_the_related_tasks_of_an_already_merged_task(self):
        merged_id = self.family(merge_attempt=merged_attempt())
        unrelated_before = self.store.get(self.other['task_id'])
        # No GitHub call is made: any subprocess launch fails the test.
        with patch.object(cli.subprocess, 'run', side_effect=AssertionError('no GitHub')):
            code, out = self.run_command(merged_id)
        self.assertEqual(code, 0)
        self.assertEqual(out['pr'], PR)
        self.assertEqual(sorted(out['marked']),
                         sorted([self.pred['task_id'], self.repair['task_id']]))
        for item in (self.pred, self.repair):
            self.assertEqual(self.state(item['task_id']), 'COMPLETED')
        self.assertEqual(self.store.get(self.other['task_id']), unrelated_before)
        # A second run changes nothing and reports the same Tasks as unchanged.
        stored = self.store.get(self.pred['task_id'])
        code, out = self.run_command(merged_id)
        self.assertEqual((code, out['marked']), (0, []))
        self.assertEqual(self.store.get(self.pred['task_id']), stored)

    def test_refuses_a_task_whose_record_does_not_prove_the_merge(self):
        merged_id = self.family()
        code, out = self.run_command(merged_id)
        self.assertEqual((code, out), (1, {'code': 'MERGE_CLOSURE_NOT_MERGED'}))
        self.assertEqual(self.state(self.pred['task_id']), 'RUNNING')
        self.assertIsNone(self.marker(self.pred['task_id']))

    def test_marker_alone_is_not_a_merge_proof(self):
        value = self.mk(merged_into={'task_id': '1' * 32, 'pr': PR})
        code, out = self.run_command(value['task_id'])
        self.assertEqual((code, out), (1, {'code': 'MERGE_CLOSURE_NOT_MERGED'}))

    def test_refuses_another_pm_session(self):
        merged_id = self.family(merge_attempt=merged_attempt())
        code, out = self.run_command(merged_id, pm_session='pm-someone-else')
        self.assertEqual((code, out), (1, {'code': 'MERGE_CLOSURE_PM_SESSION_DENIED'}))
        self.assertIsNone(self.marker(self.pred['task_id']))

    def test_refuses_an_abandoned_task(self):
        merged_id = self.family(merge_attempt=merged_attempt())
        self.store.abandon(merged_id, pm_session_id=self.session, reason='abandoned in test')
        code, out = self.run_command(merged_id)
        self.assertEqual((code, out), (1, {'code': 'MERGE_CLOSURE_TASK_ABANDONED'}))
        self.assertIsNone(self.marker(self.pred['task_id']))

    def test_refuses_an_unknown_task(self):
        code, out = self.run_command('0' * 32)
        self.assertEqual((code, out), (1, {'code': 'MERGE_CLOSURE_TASK_NOT_FOUND'}))

    def test_reports_one_fixed_code_when_a_related_task_fails(self):
        merged_id = self.family(merge_attempt=merged_attempt())
        self.store.failing = {self.repair['task_id']}
        code, out = self.run_command(merged_id)
        self.assertEqual((code, out), (1, {'code': 'MERGE_CLOSURE_FAILED'}))
        self.assertEqual(self.state(self.pred['task_id']), 'COMPLETED')
        self.assertEqual(self.state(self.repair['task_id']), 'RUNNING')
        self.store.failing = set()
        code, out = self.run_command(merged_id)
        self.assertEqual((code, out['marked']), (0, [self.repair['task_id']]))
        self.assertEqual(self.state(self.repair['task_id']), 'COMPLETED')

    def test_parser_registers_the_command(self):
        import argparse
        parser = argparse.ArgumentParser()
        actions = parser.add_subparsers(dest='action')
        cli.add_task_submission_parsers(actions)
        args = parser.parse_args(['merge-closure', 'f' * 32, '--pm-session', self.session])
        self.assertEqual((args.action, args.task_id, args.pm_session),
                         ('merge-closure', 'f' * 32, self.session))
        with self.assertRaises(SystemExit), patch('sys.stderr', new_callable=io.StringIO):
            parser.parse_args(['merge-closure', 'f' * 32])

    def test_command_is_in_the_task_action_table_without_fresh_source(self):
        from llmtool.cli import TASK_ACTIONS
        self.assertEqual(TASK_ACTIONS['merge-closure'],
                         ('run_task_merge_closure', False))
        self.assertTrue(callable(getattr(cli, 'run_task_merge_closure')))
        self.assertEqual(list(TASK_ACTIONS), sorted(TASK_ACTIONS))

    def test_merged_task_without_related_tasks_changes_nothing(self):
        plain = self.mk(merge_attempt=merged_attempt())
        code, out = self.run_command(plain['task_id'])
        self.assertEqual(code, 0)
        self.assertEqual((out['marked'], out['unchanged']), ([], []))


if __name__ == '__main__':
    unittest.main()
