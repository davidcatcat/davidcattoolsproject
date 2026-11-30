"""#1019: ACK a published repair's Developer-result events; no poll event when closed.

An in-memory store and synthetic values only. The git proof helpers and the
advance reads are replaced; no git, GitHub or provider call is made.
"""

import copy
import unittest
from unittest.mock import patch

from llmtool import github_events, task_advance
from test_event_ack_lineage_1019 import (BASE, CURRENT, EARLIER, FAILED, NEWER, OTHER, REPAIR,
                                         SECOND, SESSION, Store, claim, event, git_proof,
                                         judge, parent, repair_task, task)

DEVELOPER_SESSION = 'developer-synthetic'
FIRST_ID, SECOND_ID = 'a' * 32, 'b' * 32


def responded_repair(task_id=REPAIR):
    """A responded repair Task holding one result event of each Developer source."""
    record = repair_task(task_id)
    record['developer']['session_id'] = DEVELOPER_SESSION
    result_event(record, FIRST_ID, 'DIRECT_D6_DEVELOPER')
    result_event(record, SECOND_ID, 'HOST_WORKER')
    return record


def result_event(record, event_id, source='HOST_WORKER', **fields):
    values = {'session_id': DEVELOPER_SESSION, 'source_sha': FAILED}
    values.update(fields)
    return event(record, event_id, source, **values)


class PublishedRepairResultTests(unittest.TestCase):
    def setUp(self):
        self.repair = responded_repair()

    def assert_pending(self, store, **context):
        with git_proof():
            self.assertEqual(judge(store, **context)['acked'], [])
        self.assertNotIn('ACKED', store.states(REPAIR))

    def test_both_sources_are_acked_once(self):
        store = Store(parent(), self.repair)
        with git_proof():
            first = judge(store)
            second = judge(store)
        self.assertEqual(first['acked'], [FIRST_ID, SECOND_ID])
        self.assertEqual(second['acked'], [])
        self.assertEqual(store.states(REPAIR), ['ACKED', 'ACKED'])
        self.assertNotIn('lineage_events_acked', first)

    def test_the_proof_alone_decides_whatever_the_step(self):
        # The publish is durably recorded; the ending of this call adds no doubt.
        store = Store(parent(), self.repair)
        with git_proof():
            self.assertEqual(judge(store, step='REFUSED')['acked'], [FIRST_ID, SECOND_ID])

    def test_the_call_that_publishes_acks_the_events(self):
        class PublishStore(Store):
            def record_published_pr(self, task_id, number, head):
                self.records[task_id]['published_pr'] = {'pr': number, 'head_sha': head}

        for published, expected in ((True, [FIRST_ID, SECOND_ID]), (False, [])):
            with self.subTest(published=published):
                store = PublishStore(parent(published_pr={'pr': 17, 'head_sha': FAILED}),
                                     copy.deepcopy(self.repair))
                outcome = {'step': 'PUBLISH', 'pr': 17,
                           'head': NEWER if published else FAILED}
                d6 = {'task_id': 'executor-1', 'result_head': NEWER,
                      'root': '/synthetic/root', 'dirty': False}
                with git_proof(), \
                     patch.object(task_advance, '_closed_train_member_head',
                                  return_value=None), \
                     patch.object(task_advance, '_d6_snapshot', return_value=d6), \
                     patch.object(task_advance, '_pr_snapshot', return_value=None), \
                     patch.object(task_advance, '_merged_review_target', return_value=None), \
                     patch.object(task_advance, 'decide', return_value='PUBLISH'), \
                     patch.object(task_advance, '_publish_task', return_value=outcome):
                    result = task_advance.advance(task_id=CURRENT, store=store,
                                                  github_get=lambda _path: [])
                self.assertEqual(result.get('acked', []), expected)
                self.assertEqual(store.states(REPAIR),
                                 ['ACKED' if published else 'PENDING'] * 2)

    def test_an_unconsumed_repair_stays_pending(self):
        cases = (
            ('not published', {'published_pr': {'pr': 17, 'head_sha': FAILED}}),
            ('no published PR', {'published_pr': None}),
            ('other PR', {'published_pr': {'pr': 18, 'head_sha': NEWER}}),
            ('claim unknown', {'review_repair_claims': [claim(state='UNKNOWN')]}),
            ('claim failed', {'review_repair_claims': [claim(state='FAILED')]}),
            ('repeated claim', {'review_repair_claims': [claim(), claim()]}),
            ('later attempt at the head', {'review_repair_claims': [claim(), claim(OTHER)]}),
        )
        for name, fields in cases:
            with self.subTest(name):
                self.assert_pending(Store(parent(**fields), copy.deepcopy(self.repair),
                                          task(OTHER)))

    def test_a_repair_without_a_response_stays_pending(self):
        self.repair['developer']['state'] = 'DEVELOPER_PENDING'
        self.assert_pending(Store(parent(), self.repair))

    def test_a_published_head_without_this_result_stays_pending(self):
        self.repair['developer']['artifact'] = 'synthetic other proposal'
        self.assert_pending(Store(parent(), self.repair))

    def test_a_failed_proof_stays_pending(self):
        store = Store(parent(), self.repair)
        with patch.object(task_advance, '_repair_published',
                          side_effect=RuntimeError('synthetic')):
            self.assertEqual(judge(store)['acked'], [])
        self.assertEqual(store.states(REPAIR), ['PENDING'] * 2)

    def test_a_second_owning_claim_stays_pending(self):
        for state in ('DISPATCHED', 'FAILED', 'UNKNOWN'):
            with self.subTest(state):
                outside = task(OTHER, review_repair_claims=[claim(state=state)])
                self.assert_pending(
                    Store(parent(), copy.deepcopy(self.repair), outside))

    def test_a_store_scan_in_doubt_stays_pending(self):
        with patch.object(task_advance.lineage_counts, 'store_records', return_value=None):
            self.assert_pending(Store(parent(), self.repair))

    def test_a_foreign_event_identity_is_never_proven_or_acked(self):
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

    def test_a_repair_task_of_another_session_is_untouched(self):
        self.repair['pm_session_id'] = 'pm-synthetic-other'
        self.assert_pending(Store(parent(), self.repair))

    def test_only_events_of_the_developer_result_are_acked(self):
        repair = responded_repair()
        repair['completion_events'] = []
        others = (
            ('1' * 32, 'DIRECT_D6_DEVELOPER', {'session_id': 'developer-ended:synthetic'}),
            ('2' * 32, 'HOST_WORKER', {'session_id': 'review-unknown:synthetic'}),
            ('3' * 32, 'HOST_WORKER', {'session_id': 'developer-synthetic-earlier'}),
            ('4' * 32, 'DIRECT_D6_DEVELOPER', {'source_sha': BASE}),
            ('5' * 32, 'GITHUB', {}),
        )
        for event_id, source, fields in others:
            result_event(repair, event_id, source, **fields)
        result_event(repair, FIRST_ID)
        store = Store(parent(), repair)
        with git_proof():
            self.assertEqual(judge(store)['acked'], [FIRST_ID])
        self.assertEqual(store.states(REPAIR), ['PENDING'] * 5 + ['ACKED'])

    def test_a_developer_record_without_its_identity_stays_pending(self):
        for key in ('session_id', 'source_sha'):
            with self.subTest(key):
                repair = copy.deepcopy(self.repair)
                del repair['developer'][key]
                for item in repair['completion_events']:
                    item[key] = None
                self.assert_pending(Store(parent(), repair))

    def test_an_event_recorded_after_the_read_stays_pending(self):
        store = Store(parent(), self.repair)

        def consumed(*_arguments):
            result_event(store.records[REPAIR], 'c' * 32)
            return True

        with patch.object(task_advance, '_repair_consumed', side_effect=consumed):
            self.assertEqual(judge(store)['acked'], [FIRST_ID, SECOND_ID])
        self.assertEqual(store.states(REPAIR), ['ACKED', 'ACKED', 'PENDING'])

    def test_an_earlier_task_keeps_its_result_events(self):
        earlier = responded_repair(EARLIER)
        store = Store(task(CURRENT, continues=EARLIER), earlier)
        with git_proof():
            self.assertEqual(judge(store)['acked'], [])
        self.assertEqual(store.states(EARLIER), ['PENDING'] * 2)

    def test_a_published_repair_of_a_repair_is_acked(self):
        middle = parent(REPAIR, review_repair_claims=[claim(SECOND)],
                        developer=repair_task()['developer'])
        store = Store(parent(), middle, responded_repair(SECOND))
        with git_proof():
            self.assertEqual(judge(store)['acked'], [FIRST_ID, SECOND_ID])
        self.assertEqual(store.states(SECOND), ['ACKED'] * 2)

    def test_a_failed_ack_is_reported_and_stays_pending(self):
        store = Store(parent(), self.repair)
        with git_proof(), patch.object(task_advance.active_pm_inbox, 'ack',
                                       side_effect=RuntimeError('synthetic')):
            result = judge(store)
        self.assertEqual((result['acked'], result['codes']), ([], ['ACK_SKIPPED']))
        self.assertEqual(store.states(REPAIR), ['PENDING'] * 2)


class PollStore(Store):
    def record_completion_event(self, task_id, *, event_id, github_metadata, **binding):
        record = self.records[task_id]
        item = dict(binding, **github_metadata, event_id=event_id, task_id=task_id,
                    pm_session_id=record['pm_session_id'], state='PENDING',
                    received_at='2026-01-02T00:00:00Z')
        record['completion_events'].append(item)
        return {'event': dict(item), 'created': True}


COMMENT_ID = 31
CLOSED_FIELDS = (('lineage closed', {'lineage': {'state': 'CLOSED'}}),
                 ('abandoned', {'abandonment': {'reason': 'synthetic'}}))


def bound_task(task_id, **fields):
    """A Task bound to PR 17 by its review claim."""
    return task(task_id, review_dispatch_claim=[
        {'pr': 17, 'head_sha': FAILED, 'version': 1, 'state': 'DISPATCHED'}], **fields)


def responses(paths, during=None):
    """A merged PR 17 with one Owner comment; during runs at the comment read."""
    def get(path):
        paths.append(path)
        if path.startswith('issues/17/comments?'):
            if during is not None:
                during()
            return [{'id': COMMENT_ID,
                     'body': '<!-- activity: type=decision actor=Owner target=PM status=GO -->',
                     'user': {'login': 'synthetic-owner'}, 'author_association': 'OWNER',
                     'created_at': 'x', 'updated_at': 'x'}]
        if path == 'pulls/17':
            return {'merged': True, 'merge_commit_sha': BASE, 'head': {'sha': NEWER}}
        if path == f'compare/{FAILED}...{NEWER}':
            return {'status': 'ahead'}
        raise AssertionError('unexpected GitHub path: ' + path)
    return get


def poll(store, get):
    return github_events.poll(store, SESSION, [17], owner_comment_ids=[COMMENT_ID],
                              github_get=get)['events']


class ClosedTaskPollTests(unittest.TestCase):
    def closed_task(self, task_id, fields):
        """A closed Task that already holds one pending GitHub event on this stream."""
        record = bound_task(task_id, **fields)
        event(record, 'd' * 32, 'GITHUB', session_id=f'github-{SESSION}-17',
              received_at='2026-01-01T00:00:00Z', sequence=0)
        return record

    def test_only_the_open_task_gets_events(self):
        for name, fields in CLOSED_FIELDS:
            with self.subTest(name):
                closed = self.closed_task(EARLIER, fields)
                store = PollStore(bound_task(CURRENT), copy.deepcopy(closed))
                paths = []
                events = poll(store, responses(paths))
                self.assertEqual([item['task_id'] for item in events], [CURRENT, CURRENT])
                self.assertEqual([item['marker_type'] for item in events],
                                 ['decision', 'merge'])
                # The stored pending event of the closed Task is unchanged.
                self.assertEqual(store.records[EARLIER], closed)
                # A closed Task's events do not move the open Task's comment cursor.
                self.assertNotIn('since=', paths[0])

    def test_only_closed_tasks_create_nothing(self):
        for name, fields in CLOSED_FIELDS:
            with self.subTest(name):
                closed = self.closed_task(CURRENT, fields)
                store = PollStore(copy.deepcopy(closed))
                self.assertEqual(poll(store, responses([])), [])
                self.assertEqual(store.records[CURRENT], closed)

    def test_a_task_closed_during_the_poll_gets_no_event(self):
        for name, fields in CLOSED_FIELDS:
            with self.subTest(name):
                store = PollStore(bound_task(CURRENT))
                events = poll(store, responses(
                    [], during=lambda: store.records[CURRENT].update(fields)))
                self.assertEqual(events, [])
                self.assertEqual(store.states(CURRENT), [])

    def test_a_task_that_is_not_closed_keeps_its_events(self):
        for name, fields in (('no lineage', {}),
                             ('open lineage', {'lineage': {'state': 'OPEN'}}),
                             ('parked lineage', {'lineage': {'state': 'PARKED'}}),
                             ('no abandonment', {'abandonment': None})):
            with self.subTest(name):
                store = PollStore(bound_task(CURRENT, **fields))
                self.assertEqual(len(poll(store, responses([]))), 2)
                self.assertEqual(store.states(CURRENT), ['PENDING'] * 2)

    def test_the_advance_merge_record_is_not_filtered(self):
        for name, fields in CLOSED_FIELDS:
            with self.subTest(name):
                record = bound_task(CURRENT, **fields)
                store = PollStore(record)
                github_events._record(store, record, 'github-task-advance', 'e' * 32,
                                      17, None, 'merge', 'MERGED', BASE)
                self.assertEqual(store.states(CURRENT), ['PENDING'])


if __name__ == '__main__':
    unittest.main()
