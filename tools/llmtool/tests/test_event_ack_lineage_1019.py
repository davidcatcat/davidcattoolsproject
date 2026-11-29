"""#1019: ACK the events of repair Tasks and of earlier Tasks a correction continues.

An in-memory store and synthetic values only. The git proof helpers are
replaced; no git, GitHub or provider call is made.
"""

import contextlib
import copy
import unittest
from unittest.mock import patch

from llmtool import (merge_train_store, review_result, task_advance, task_completion,
                     task_submission_cli)

CURRENT, EARLIER, REPAIR, OTHER = ('1' * 32, '2' * 32, '3' * 32, '4' * 32)
SECOND = '0' * 31 + '1'
RUN = '5' * 32
SESSION = 'pm-synthetic-session'
BASE, FAILED, NEWER = ('a' * 40, 'b' * 40, 'c' * 40)
DIGEST = 'd' * 64
OUTCOME = {'result': 'ADMISSION_DENIED', 'code': 'MODULE_NOT_ADMITTED',
           'executor_task': 'executor-1', 'sha': FAILED, 'modules': []}


class Store:
    def __init__(self, *records):
        self.records = {record['task_id']: record for record in records}

    def get(self, task_id):
        return copy.deepcopy(self.records[task_id])

    def task_ids(self):
        return list(self.records)

    def _event(self, task_id, event_id):
        return next(event for event in self.records[task_id]['completion_events']
                    if event['event_id'] == event_id)

    def consume_completion_event(self, task_id, event_id, *, pm_session_id,
                                 pm_decision_sha256):
        self._event(task_id, event_id).update(
            state='PM_CONSUMED', pm_decision_sha256=pm_decision_sha256)

    def ack_completion_event(self, task_id, event_id, *, pm_session_id,
                             pm_decision_sha256):
        event = self._event(task_id, event_id)
        created = event['state'] != 'ACKED'
        event['state'] = 'ACKED'
        return {'event': dict(event), 'created': created}

    def states(self, task_id):
        return [event['state'] for event in self.records[task_id]['completion_events']]


def task(task_id, **fields):
    record = {'task_id': task_id, 'run_id': RUN, 'pm_session_id': SESSION,
              'completion_events': [], 'review_repair_claims': [],
              'review_dispatch_claim': []}
    record.update(fields)
    return record


def event(record, event_id, source='HOST_WORKER', **fields):
    item = {'event_id': event_id, 'task_id': record['task_id'], 'run_id': record['run_id'],
            'pm_session_id': SESSION, 'session_id': 'synthetic-' + event_id,
            'source': source, 'source_sha': FAILED, 'payload_sha256': DIGEST,
            'state': 'PENDING', 'pm_decision_sha256': None}
    item.update(fields)
    record['completion_events'].append(item)
    return item


def replaced_review(record, pr=17):
    """A BLOCKED review that a higher formal claim replaced: its action is recorded."""
    record['review_dispatch_claim'] = [
        {'pr': pr, 'head_sha': FAILED, 'version': 1, 'state': 'COMPLETED'},
        {'pr': pr, 'head_sha': FAILED, 'version': 2, 'state': 'DISPATCHED'}]
    event_id = review_result.verdict_event_id(
        record['task_id'], record['run_id'], FAILED, 1, 'REVIEW_BLOCKED', None)
    return event(record, event_id, 'REVIEWER', session_id='review-' + event_id)


def read_outcome(record):
    """A remote-test outcome the call reads at its start."""
    record['remote_test_outcomes'] = [dict(OUTCOME)]
    return event(record, '6' * 32, 'EC2_REMOTE_TEST', session_id='remote-test-executor-1',
                 payload_sha256=task_advance._event_payload_digest(OUTCOME))


def claim(repair_id=REPAIR, state='DISPATCHED'):
    return {'repair_task_id': repair_id, 'executor_task': 'executor-1', 'pr': 17,
            'head_sha': FAILED, 'version': 1, 'state': state, 'comment_id': 9}


def parent(task_id=CURRENT, **fields):
    values = {
        'review_repair_claims': [claim()],
        'published_pr': {'pr': 17, 'head_sha': NEWER},
        'developer': {'source_sha': BASE},
        'completion': {'executor_task_id': 'executor-1', 'evidence': {
            'common_dir': '/synthetic/common', 'root': '/synthetic/root',
            'branch': 'synthetic'}}}
    values.update(fields)
    return task(task_id, **values)


def repair_task(task_id=REPAIR):
    return task(task_id, developer={
        'state': 'DEVELOPER_RESPONDED', 'source_sha': FAILED,
        'artifact': 'synthetic proposal', 'artifact_sha256': DIGEST})


@contextlib.contextmanager
def git_proof():
    """The repair-head proof with its git reads replaced; yields the segment reader."""
    segments = [(None, None, BASE, FAILED),
                ('synthetic proposal', DIGEST, FAILED, NEWER)]
    with patch.object(task_completion, 'read_authenticated_main_sha', return_value=BASE), \
         patch.object(task_completion, 'ensure_main_commit', return_value=True), \
         patch.object(task_completion, '_reject_legacy_grafts'), \
         patch.object(task_completion, '_is_ancestor', return_value=True), \
         patch.object(task_completion, '_developer_tip', return_value=NEWER), \
         patch.object(task_submission_cli, '_repair_made_no_commit', return_value=False), \
         patch.object(task_submission_cli, '_repair_head_admitted', return_value=True), \
         patch.object(task_submission_cli, '_completion_repair_artifact_segments',
                      return_value=segments) as reader:
        yield reader


def judge(store, step='WAITING_REPAIR', codes=(), **context):
    """The lineage ACK of one call that started now and ended with step."""
    values = {'read_outcomes': frozenset(), 'review_events': frozenset(),
              'github_get': lambda _path: [],
              'lineage': task_advance._lineage_ack_start(store, store.get(CURRENT))}
    values.update(context)
    return task_advance._ack_lineage_events(
        {'step': step, 'codes': list(codes), 'acked': []}, store, CURRENT, values)


class RepairTaskEventTests(unittest.TestCase):
    def setUp(self):
        self.repair = repair_task()
        self.outcome = read_outcome(self.repair)
        self.review = replaced_review(self.repair)
        event(self.repair, '7' * 32, 'REVIEWER', session_id='review-' + '7' * 32)

    def test_consumed_repair_events_follow_the_rules_and_repeat_is_inert(self):
        store = Store(parent(), self.repair)
        with git_proof():
            first = judge(store)
            second = judge(store)
        self.assertEqual(first['acked'], [self.outcome['event_id'], self.review['event_id']])
        self.assertEqual(second['acked'], [])
        # The unmatched REVIEWER event stays pending.
        self.assertEqual(store.states(REPAIR), ['ACKED', 'ACKED', 'PENDING'])
        self.assertNotIn('lineage_events_acked', first)

    def test_a_refused_call_handles_no_outcome(self):
        store = Store(parent(), self.repair)
        with git_proof():
            result = judge(store, step='REFUSED')
        self.assertEqual(result['acked'], [self.review['event_id']])

    def test_an_unconsumed_repair_stays_pending(self):
        cases = (
            ('not published', {'published_pr': {'pr': 17, 'head_sha': FAILED}}),
            ('other PR', {'published_pr': {'pr': 18, 'head_sha': NEWER}}),
            ('claim unknown', {'review_repair_claims': [claim(state='UNKNOWN')]}),
            ('later attempt at the head', {'review_repair_claims': [claim(), claim(OTHER)]}),
        )
        for name, fields in cases:
            with self.subTest(name):
                store = Store(parent(**fields), copy.deepcopy(self.repair), task(OTHER))
                with git_proof():
                    self.assertEqual(judge(store)['acked'], [])

    def test_a_repair_without_a_response_stays_pending(self):
        self.repair['developer']['state'] = 'DEVELOPER_PENDING'
        store = Store(parent(), self.repair)
        with git_proof():
            self.assertEqual(judge(store)['acked'], [])

    def test_identity_is_checked_before_the_repair_head_proof(self):
        for key, value in (('pm_session_id', 'pm-synthetic-other'), ('run_id', '8' * 32),
                           ('task_id', OTHER)):
            with self.subTest(key):
                repair = copy.deepcopy(self.repair)
                for item in repair['completion_events']:
                    item[key] = value
                store = Store(parent(), repair)
                with git_proof() as reader:
                    self.assertEqual(judge(store)['acked'], [])
                reader.assert_not_called()

    def test_a_repair_also_claimed_outside_the_lineage_stays_pending(self):
        # The walk from CURRENT never reaches OTHER, which claims the same repair.
        for state in ('DISPATCHED', 'FAILED'):
            with self.subTest(state):
                outside = task(OTHER, review_repair_claims=[claim(state=state)])
                store = Store(parent(), copy.deepcopy(self.repair), outside)
                with git_proof():
                    self.assertEqual(judge(store)['acked'], [])
                self.assertEqual(store.states(REPAIR), ['PENDING'] * 3)

    def test_a_store_scan_in_doubt_keeps_the_repair_pending(self):
        store = Store(parent(), self.repair)
        with git_proof(), patch.object(task_advance.lineage_counts, 'store_records',
                                       return_value=None):
            self.assertEqual(judge(store)['acked'], [])
        self.assertEqual(store.states(REPAIR), ['PENDING'] * 3)

    def test_a_repair_task_of_another_session_is_untouched(self):
        self.repair['pm_session_id'] = 'pm-synthetic-other'
        store = Store(parent(), self.repair)
        with git_proof() as reader:
            self.assertEqual(judge(store)['acked'], [])
        reader.assert_not_called()


class NestedRepairEventTests(unittest.TestCase):
    """A published repair Task owns a published repair Task of its own."""

    def setUp(self):
        self.middle = parent(REPAIR, review_repair_claims=[claim(SECOND)],
                             developer=repair_task()['developer'])
        self.first = read_outcome(self.middle)
        self.last = repair_task(SECOND)
        self.second = read_outcome(self.last)
        self.second['event_id'] = '0' * 32

    def store(self, *extra, **changes):
        middle = dict(self.middle, **changes)
        return Store(*copy.deepcopy((parent(), middle, self.last, *extra)))

    def members(self, store):
        return [(member, owner) for member, owner, _values in
                task_advance._lineage_ack_start(store, store.get(CURRENT))]

    def test_a_repair_of_a_repair_is_judged_before_merge(self):
        store = self.store()
        with git_proof():
            first = judge(store)
            second = judge(store)
        self.assertEqual(first['acked'], [self.first['event_id'], self.second['event_id']])
        self.assertEqual(second['acked'], [])
        self.assertEqual(store.states(SECOND), ['ACKED'])

    def test_an_unpublished_second_repair_stays_pending(self):
        store = self.store(published_pr={'pr': 17, 'head_sha': FAILED})
        with git_proof():
            self.assertEqual(judge(store)['acked'], [self.first['event_id']])
        self.assertEqual(store.states(SECOND), ['PENDING'])

    def test_a_second_repair_of_another_identity_stays_pending(self):
        self.second['run_id'] = '8' * 32
        store = self.store()
        with git_proof():
            self.assertEqual(judge(store)['acked'], [self.first['event_id']])
        self.assertEqual(store.states(SECOND), ['PENDING'])

    def test_a_middle_record_with_another_id_is_not_walked(self):
        store = self.store()
        store.records[REPAIR]['task_id'] = OTHER
        self.assertEqual(self.members(store), [])

    def test_a_loop_between_repair_tasks_stays_pending(self):
        self.last['review_repair_claims'] = [claim(REPAIR)]
        store = self.store()
        self.assertEqual(self.members(store), [])
        with git_proof():
            self.assertEqual(judge(store)['acked'], [])

    def test_a_loop_below_the_first_repair_keeps_the_loop_pending(self):
        self.last['review_repair_claims'] = [claim(OTHER)]
        third = task(OTHER, review_repair_claims=[claim(SECOND)])
        self.assertEqual(self.members(self.store(third)), [(REPAIR, CURRENT)])

    def test_a_repair_claiming_the_advanced_task_is_doubt(self):
        self.last['review_repair_claims'] = [claim(CURRENT)]
        self.assertEqual(self.members(self.store()), [])

    def test_a_second_repair_with_two_parents_is_doubt(self):
        both = parent(review_repair_claims=[claim(), claim(SECOND)])
        store = Store(both, self.middle, self.last)
        self.assertEqual(self.members(store), [(REPAIR, CURRENT)])


class EarlierTaskEventTests(unittest.TestCase):
    def setUp(self):
        self.current = task(CURRENT, continues=EARLIER,
                            published_pr={'pr': 18, 'head_sha': NEWER})
        self.earlier = task(EARLIER, published_pr={'pr': 17, 'head_sha': FAILED})
        self.review = replaced_review(self.earlier)
        self.unmatched = event(self.earlier, '7' * 32, 'REVIEWER',
                               session_id='review-' + '7' * 32)

    def test_a_continued_task_is_judged_on_its_own_record(self):
        for pr in (17, 18):
            with self.subTest(pr=pr):
                current = dict(self.current, published_pr={'pr': pr, 'head_sha': NEWER})
                store = Store(current, copy.deepcopy(self.earlier))
                self.assertEqual(judge(store)['acked'], [self.review['event_id']])
                self.assertEqual(store.states(EARLIER), ['ACKED', 'PENDING'])
                self.assertEqual(judge(store)['acked'], [])

    def test_a_review_recorded_during_the_call_stays_pending(self):
        store = Store(self.current, self.earlier)
        start = [(member, owner, dict(values, review_events=frozenset()))
                 for member, owner, values in
                 task_advance._lineage_ack_start(store, store.get(CURRENT))]
        self.assertEqual(judge(store, lineage=start)['acked'], [])

    def test_a_forked_or_broken_continuation_stays_pending(self):
        fork = task(OTHER, continues=EARLIER)
        broken = dict(self.earlier, continues='9' * 32)
        for name, records in (('fork', (self.current, self.earlier, fork)),
                              ('broken link', (self.current, broken))):
            with self.subTest(name):
                store = Store(*copy.deepcopy(records))
                self.assertEqual(judge(store)['acked'], [])

    def test_an_unrelated_task_is_out_of_scope(self):
        unrelated = task(OTHER)
        replaced_review(unrelated)
        store = Store(self.current, self.earlier, unrelated)
        judge(store)
        self.assertEqual(store.states(OTHER), ['PENDING'])

    def test_a_continued_repair_task_brings_its_parent(self):
        current = task(CURRENT, continues=REPAIR)
        store = Store(current, repair_task(), parent(EARLIER))
        self.assertEqual(
            [(member, owner) for member, owner, _values in
             task_advance._lineage_ack_start(store, store.get(CURRENT))],
            [(REPAIR, None), (EARLIER, None)])

    def test_a_forked_parent_of_a_continued_repair_task_is_doubt(self):
        current = task(CURRENT, continues=REPAIR)
        store = Store(current, repair_task(), parent(EARLIER),
                      task(OTHER, continues=EARLIER), task('9' * 32, continues=EARLIER))
        self.assertEqual(
            task_advance._lineage_ack_start(store, store.get(CURRENT)), [])


def merged(**changes):
    """The record fields of a Task whose own merge claim is MERGED."""
    attempt = {'pr': 18, 'head_sha': NEWER, 'state': 'MERGED'}
    attempt.update(changes)
    return {'published_pr': {'pr': 18, 'head_sha': NEWER}, 'merge_attempt': attempt}


def merge_marker(record, **fields):
    """A GITHUB merge event on record; fields give its PR and merge SHA."""
    return event(record, 'e' * 32, 'GITHUB', session_id='github-task-advance',
                 marker_type='merge', marker_status='MERGED', **fields)


class MergedLineageTests(unittest.TestCase):
    def setUp(self):
        self.current = task(CURRENT, continues=EARLIER, **merged())
        self.earlier = task(EARLIER, review_repair_claims=[claim(state='FAILED')])
        self.repair = repair_task()
        event(self.current, 'a' * 32, 'REVIEWER')
        event(self.earlier, 'b' * 32)
        event(self.repair, 'c' * 32, 'DIRECT_D6_DEVELOPER')

    def store(self, *extra):
        return Store(*copy.deepcopy((self.current, self.earlier, self.repair, *extra)))

    def test_every_remaining_event_is_acked_and_counted_once(self):
        for step in ('CLOSED', 'MERGED'):
            with self.subTest(step):
                store = self.store()
                first = judge(store, step=step)
                self.assertEqual(sorted(first['acked']), ['a' * 32, 'b' * 32, 'c' * 32])
                self.assertEqual(first['lineage_events_acked'], 3)
                second = judge(store, step=step)
                self.assertEqual(second['acked'], [])
                self.assertNotIn('lineage_events_acked', second)

    def test_another_sessions_event_is_untouched(self):
        self.repair['completion_events'][0]['pm_session_id'] = 'pm-synthetic-other'
        store = self.store()
        self.assertEqual(judge(store, step='CLOSED')['lineage_events_acked'], 2)
        self.assertEqual(store.states(REPAIR), ['PENDING'])

    def test_a_call_that_did_not_close_or_failed_acks_nothing(self):
        cases = (('other step', {'step': 'WAITING_REVIEW'}),
                 ('merge refused', {'step': 'MERGE_REFUSED'}),
                 ('close failed', {'step': 'MERGED', 'codes': ['LINEAGE_CLOSE_FAILED']}),
                 ('call failed', {'step': 'CLOSED', 'failed': True}))
        for name, arguments in cases:
            with self.subTest(name):
                self.assertEqual(judge(self.store(), **arguments)['acked'], [])

    def test_no_recorded_merge_acks_nothing(self):
        for attempt in (None, merged(state='UNKNOWN')['merge_attempt']):
            with self.subTest(attempt=attempt):
                self.current['merge_attempt'] = attempt
                self.assertEqual(judge(self.store(), step='CLOSED')['acked'], [])

    def assert_all_pending(self, store, **context):
        self.assertEqual(judge(store, step='CLOSED', **context)['acked'], [])
        for task_id in (CURRENT, EARLIER, REPAIR):
            self.assertNotIn('ACKED', store.states(task_id))

    def test_a_merge_claim_not_bound_to_the_task_pr_and_head_is_doubt(self):
        cases = (('other PR', {'pr': 99}), ('no PR', {'pr': None}),
                 ('no head', {'head_sha': None}), ('short head', {'head_sha': 'c' * 7}))
        for name, changes in cases:
            with self.subTest(name):
                self.current.update(merged(**changes))
                self.assert_all_pending(self.store())

    def test_the_published_pr_merge_event_counts_as_the_merge(self):
        del self.current['merge_attempt']
        merge_marker(self.current, issue_number=18, merge_sha=BASE)
        self.assertEqual(judge(self.store(), step='CLOSED')['lineage_events_acked'], 4)

    def test_an_incomplete_or_foreign_merge_event_is_not_the_merge(self):
        del self.current['merge_attempt']
        cases = (('no PR or SHA', {}, None),
                 ('no SHA', {'issue_number': 18}, None),
                 ('no PR', {'merge_sha': BASE}, None),
                 ('other PR', {'issue_number': 99, 'merge_sha': BASE}, None),
                 ('other verified PR', {'issue_number': 99, 'merge_sha': BASE},
                  (98, BASE)),
                 ('other verified SHA', {'issue_number': 99, 'merge_sha': BASE},
                  (99, FAILED)),
                 ('verified but not recorded', None, (99, BASE)))
        for name, fields, verified in cases:
            with self.subTest(name):
                current = copy.deepcopy(self.current)
                if fields is not None:
                    merge_marker(current, **fields)
                store = Store(*copy.deepcopy((current, self.earlier, self.repair)))
                self.assert_all_pending(store, verified_merge=verified)

    def test_the_merge_event_this_call_verified_counts_as_the_merge(self):
        del self.current['merge_attempt']
        merge_marker(self.current, issue_number=99, merge_sha=BASE)
        result = judge(self.store(), step='CLOSED', verified_merge=(99, BASE))
        self.assertEqual(result['lineage_events_acked'], 4)

    def test_a_train_merge_event_must_be_bound_to_this_task_and_head(self):
        del self.current['merge_attempt']
        self.current['completion'] = {'evidence': {'result': {'result_head': NEWER}}}
        merge_marker(self.current, issue_number=99, merge_sha=BASE)
        train = {'state': 'MERGED', 'train_pr': 99, 'merge_sha': BASE}
        cases = (('other Task', OTHER, NEWER, 0), ('other head', CURRENT, FAILED, 0),
                 ('this Task', CURRENT, NEWER, 4))
        for name, task_id, head, count in cases:
            with self.subTest(name):
                found = dict(train, members=[{'task_id': task_id, 'head': head}])
                with patch.object(merge_train_store, 'find_by_pr', return_value=found):
                    result = judge(self.store(), step='CLOSED')
                self.assertEqual(len(result['acked']), count)

    def test_advance_binds_the_integration_merge_it_verified(self):
        del self.current['merge_attempt']
        store = self.store()

        def record_event(*arguments):
            merge_marker(store.records[CURRENT], issue_number=arguments[4],
                         merge_sha=arguments[8], state='ACKED')

        with patch.object(task_advance, '_merged_review_target',
                          return_value=(99, BASE)):
            result = task_advance.advance(
                task_id=CURRENT, store=store, github_get=lambda _path: [],
                record_github_event_call=record_event)
        self.assertEqual(result['step'], 'CLOSED')
        self.assertEqual(result['lineage_events_acked'], 3)
        for task_id in (EARLIER, REPAIR):
            self.assertEqual(store.states(task_id), ['ACKED'])

    def test_an_open_member_or_open_successor_keeps_the_lineage_pending(self):
        with self.subTest('open successor'):
            store = self.store(task(OTHER, continues=CURRENT))
            self.assertEqual(judge(store, step='CLOSED')['acked'], [])
        with self.subTest('open member'):
            self.earlier['lineage'] = {'state': 'OPEN'}
            self.assertEqual(judge(self.store(), step='CLOSED')['acked'], [])

    def test_a_closed_member_and_an_abandoned_successor_are_acked(self):
        self.earlier['lineage'] = {'state': 'CLOSED'}
        successor = task(OTHER, continues=CURRENT, abandonment={'reason': 'synthetic'})
        event(successor, 'f' * 32)
        result = judge(self.store(successor), step='CLOSED')
        self.assertEqual(result['lineage_events_acked'], 4)

    def closed_successor(self, task_id, predecessor, event_id):
        record = task(task_id, continues=predecessor,
                      abandonment={'reason': 'synthetic'})
        event(record, event_id)
        return record

    def test_a_fork_after_a_task_without_continues_acks_nothing(self):
        current = task(CURRENT, **merged())
        event(current, 'a' * 32, 'REVIEWER')
        first = self.closed_successor(EARLIER, CURRENT, 'b' * 32)
        second = self.closed_successor(OTHER, CURRENT, 'f' * 32)
        for step in ('CLOSED', 'MERGED'):
            with self.subTest(step):
                store = Store(*copy.deepcopy((current, first, second)))
                self.assertEqual(judge(store, step=step)['acked'], [])
                for task_id in (CURRENT, EARLIER, OTHER):
                    self.assertEqual(store.states(task_id), ['PENDING'])
        # One closed successor is no fork.
        store = Store(*copy.deepcopy((current, first)))
        self.assertEqual(judge(store, step='CLOSED')['lineage_events_acked'], 2)

    def test_a_fork_after_a_repair_task_acks_nothing(self):
        store = self.store(self.closed_successor(OTHER, REPAIR, 'f' * 32),
                           self.closed_successor('9' * 32, REPAIR, 'e' * 32))
        self.assertEqual(judge(store, step='CLOSED')['acked'], [])
        for task_id in (CURRENT, EARLIER, REPAIR, OTHER, '9' * 32):
            self.assertEqual(store.states(task_id), ['PENDING'])

    def repair_graph(self, claims, state='DISPATCHED'):
        """A merged CURRENT and three other Tasks, one unmatched REVIEWER event each.

        claims maps an owner Task to the repair Tasks its claims name.
        """
        records = []
        for task_id, letter in zip((CURRENT, REPAIR, SECOND, OTHER), 'abcf'):
            record = task(task_id, review_repair_claims=[
                claim(repair_id, state) for repair_id in claims.get(task_id, ())])
            if task_id == CURRENT:
                record.update(merged())
            event(record, letter * 32, 'REVIEWER')
            records.append(record)
        return Store(*records)

    def test_a_repair_loop_or_a_second_owner_acks_nothing(self):
        cases = (
            ('self link', {CURRENT: [CURRENT]}),
            ('loop to the merged Task', {CURRENT: [REPAIR], REPAIR: [CURRENT]}),
            ('longer loop to the merged Task',
             {CURRENT: [REPAIR], REPAIR: [SECOND], SECOND: [CURRENT]}),
            ('repair self link', {CURRENT: [REPAIR], REPAIR: [REPAIR]}),
            ('nested loop', {CURRENT: [REPAIR], REPAIR: [SECOND], SECOND: [REPAIR]}),
            ('two walked owners', {CURRENT: [REPAIR, SECOND], SECOND: [REPAIR]}),
            ('owner outside the walk', {CURRENT: [REPAIR], OTHER: [REPAIR]}),
            ('outside owner of a nested repair',
             {CURRENT: [REPAIR], REPAIR: [SECOND], OTHER: [SECOND]}),
            ('two owners of the merged Task', {REPAIR: [CURRENT], OTHER: [CURRENT]}),
            ('repeated claim', {CURRENT: [REPAIR, REPAIR]}),
        )
        for name, claims in cases:
            for state in ('DISPATCHED', 'FAILED', 'UNKNOWN'):
                for step in ('CLOSED', 'MERGED'):
                    with self.subTest(name, state=state, step=step):
                        store = self.repair_graph(claims, state)
                        self.assertIsNone(task_advance._closed_lineage(store, CURRENT))
                        result = judge(store, step=step)
                        self.assertEqual(result['acked'], [])
                        self.assertNotIn('lineage_events_acked', result)
                        for task_id in (CURRENT, REPAIR, SECOND, OTHER):
                            self.assertEqual(store.states(task_id), ['PENDING'])

    def test_a_nested_repair_lineage_is_acked_once(self):
        for state in ('DISPATCHED', 'FAILED', 'UNKNOWN'):
            for step in ('CLOSED', 'MERGED'):
                with self.subTest(state=state, step=step):
                    store = self.repair_graph(
                        {CURRENT: [REPAIR], REPAIR: [SECOND]}, state)
                    first = judge(store, step=step)
                    self.assertEqual(sorted(first['acked']),
                                     ['a' * 32, 'b' * 32, 'c' * 32])
                    self.assertEqual(first['lineage_events_acked'], 3)
                    self.assertEqual(judge(store, step=step)['acked'], [])
                    self.assertEqual(store.states(OTHER), ['PENDING'])

    def test_a_closed_successor_of_a_nested_repair_is_acked(self):
        store = self.repair_graph({CURRENT: [REPAIR], REPAIR: [SECOND]})
        successor = self.closed_successor('9' * 32, SECOND, 'e' * 32)
        store.records[successor['task_id']] = successor
        self.assertEqual(judge(store, step='CLOSED')['lineage_events_acked'], 4)
        self.assertEqual(store.states('9' * 32), ['ACKED'])
        self.assertEqual(judge(store, step='CLOSED')['acked'], [])

    def test_a_continued_repair_reached_twice_is_no_loop(self):
        # REPAIR is covered by the continuation and by its one owner's claim.
        current = task(CURRENT, continues=REPAIR, **merged())
        event(current, 'a' * 32, 'REVIEWER')
        owner = task(EARLIER, review_repair_claims=[claim()])
        event(owner, 'b' * 32, 'REVIEWER')
        repair = task(REPAIR)
        event(repair, 'c' * 32, 'REVIEWER')
        for step in ('CLOSED', 'MERGED'):
            with self.subTest(step):
                store = Store(*copy.deepcopy((current, owner, repair)))
                first = judge(store, step=step)
                self.assertEqual(first['lineage_events_acked'], 3)
                self.assertEqual(judge(store, step=step)['acked'], [])

    def test_an_unreadable_repair_task_is_doubt(self):
        store = self.store()
        del store.records[REPAIR]
        self.assertEqual(judge(store, step='CLOSED')['acked'], [])

    def test_a_failed_ack_is_reported_and_stays_pending(self):
        store = self.store()
        with patch.object(task_advance.active_pm_inbox, 'ack',
                          side_effect=RuntimeError('synthetic')):
            result = judge(store, step='CLOSED')
        self.assertEqual((result['acked'], result['codes']), ([], ['ACK_SKIPPED']))
        self.assertEqual(store.states(CURRENT), ['PENDING'])

    def test_an_event_another_call_acked_first_is_not_counted(self):
        store = self.store()
        real = task_advance.active_pm_inbox.ack

        def raced(store_, event_id, session_key, task_id=None):
            if event_id == 'b' * 32:
                # Another advance ACKs it after this call's lineage snapshot.
                real(store_, event_id, session_key, task_id=task_id)
            return real(store_, event_id, session_key, task_id=task_id)
        with patch.object(task_advance.active_pm_inbox, 'ack', side_effect=raced):
            result = judge(store, step='CLOSED')
        self.assertEqual(sorted(result['acked']), ['a' * 32, 'c' * 32])
        self.assertEqual(result['lineage_events_acked'], 2)
        self.assertNotIn('ACK_SKIPPED', result['codes'])
        for task_id in (CURRENT, EARLIER, REPAIR):
            self.assertEqual(store.states(task_id), ['ACKED'])

    def test_advance_reports_the_closed_lineage(self):
        store = self.store()
        with patch.object(task_advance, '_closed_train_member_head', return_value=NEWER):
            result = task_advance.advance(task_id=CURRENT, store=store,
                                          github_get=lambda _path: [])
        self.assertEqual(result['step'], 'CLOSED')
        self.assertEqual(result['lineage_events_acked'], 3)
        for task_id in (CURRENT, EARLIER, REPAIR):
            self.assertEqual(store.states(task_id), ['ACKED'])


if __name__ == '__main__':
    unittest.main()
