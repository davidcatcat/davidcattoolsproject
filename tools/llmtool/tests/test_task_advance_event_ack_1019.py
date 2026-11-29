"""task advance acknowledges the completion events whose action is done (#1019).

R1 handled exact-head remote-test and Reviewer events, R2 the events of repair
and earlier Tasks, R3 nothing early, R4 fail closed and idempotent. No provider
or GitHub call is made.
"""

import io
import json
import os
import tempfile
import unittest
import uuid
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

import test_task_advance as fixtures
from llmtool import active_pm_inbox, review_result, task_advance, task_submission_cli
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture

HEAD = fixtures.HEAD
NEW_HEAD = 'b' * 40
OLD_HEAD = 'c' * 40
SESSION = 'pm-session'
PARENT = '1' * 32
REPAIR = '3' * 32
EARLIER = '4' * 32
SUCCESSOR = '5' * 32
ROOT = '6' * 32
SIBLING = '7' * 32
EVENT_AT = '2026-11-29T00:00:00Z'
CLAIMED_AT = '2026-11-29T00:00:10Z'
LATER_AT = '2026-11-29T00:00:20Z'


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


def event(number, source='DIRECT_D6_DEVELOPER', source_sha=HEAD, **changes):
    value = {'event_id': format(number, '032x'), 'source': source,
             'source_sha': source_sha, 'state': 'PENDING', 'pm_session_id': SESSION}
    value.update(changes)
    return value


def parent(**changes):
    return fixtures.base_record(pm_session_id=SESSION, **changes)


def active_parent(**changes):
    """A parent the real remote-test event producers accept."""
    return parent(
        pm_provenance={'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False},
        backend_session_semantics='ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL', **changes)


def task(task_id, events=(), developer_state='DEVELOPER_RESPONDED', **changes):
    value = {'task_id': task_id, 'pm_session_id': SESSION,
             'developer': {'state': developer_state},
             'completion_events': list(events)}
    value.update(changes)
    return value


def claim(state='DISPATCHED', head=HEAD, repair=REPAIR, family='pr-17'):
    return {'repair_task_id': repair, 'head_sha': head, 'state': state,
            'family': family, 'pr': 17, 'claimed_at': CLAIMED_AT}


def review_claim(version=1, state='DISPATCHED', head=HEAD):
    return {'pr': 17, 'head_sha': head, 'version': version, 'state': state,
            'claimed_at': CLAIMED_AT}


def ready_completion(head=HEAD, stage='READY'):
    return {'executor_task_id': 'executor-1', 'state': 'PM_EVIDENCE_READY',
            'evidence': {'result': {'result_head': head},
                         'review_pr_ci': {'stage': stage}}}


class Store:
    """In-memory Task records with a by-session ACK like the inbox one."""

    def __init__(self, *records):
        self.records = {record['task_id']: record for record in records}
        self.ack_calls = []
        self.failing = set()
        self.received_at = EVENT_AT

    def get(self, task_id):
        if task_id not in self.records:
            raise LLMToolError('Task record is unavailable')
        return self.records[task_id]

    def task_ids(self):
        return list(self.records)

    def record_published_pr(self, task_id, pr, head):
        self.records[task_id]['published_pr'] = {'pr': pr, 'head_sha': head}

    def record_completion_event(self, task_id, **values):
        record = self.records[task_id]
        saved = dict(values, task_id=task_id, state='PENDING',
                     pm_session_id=record['pm_session_id'], received_at=self.received_at)
        record['completion_events'].append(saved)
        return {'event': saved, 'created': True}

    def ack(self, _store, event_id, session_key, task_id=None):
        self.ack_calls.append((event_id, session_key, task_id))
        if event_id in self.failing:
            raise LLMToolError('completion event could not be acknowledged')
        for record in self.records.values():
            if (record.get('pm_session_id') != session_key or
                    task_id not in (None, record['task_id'])):
                continue
            for stored in record.get('completion_events', []):
                if stored.get('event_id') == event_id:
                    stored['state'] = 'ACKED'
                    return {'acknowledged_now': True}
        raise LLMToolError('completion event not found for this PM session')

    def states(self, task_id):
        return [stored['state'] for stored in self.records[task_id]['completion_events']]


class AckCase(unittest.TestCase):
    def store(self, *records):
        store = Store(*records)
        patcher = patch.object(task_advance.active_pm_inbox, 'ack', side_effect=store.ack)
        patcher.start()
        self.addCleanup(patcher.stop)
        return store

    def settle(self, store, head=HEAD, step='WAITING_CI', review_ids=None):
        return task_advance._ack_consumed_events(
            {'step': step, 'codes': []}, store.get(PARENT), store, head, review_ids)


class RemoteTestEventTests(AckCase):
    def receipt_event(self, store, result, digest_text='1'):
        record = store.get(PARENT)
        receipt = fixtures.remote_receipt(
            record, result=result, pm_session=SESSION, command_digest=digest_text * 64)
        record.setdefault('remote_test_receipts', []).append(receipt)
        return active_pm_inbox.record_remote_test_event(store, PARENT, receipt)

    def test_pass_is_acked_by_the_advance_that_dispatches_the_review(self):
        store = self.store(active_parent())
        saved = self.receipt_event(store, 'PASS')

        def dispatch(**_kwargs):
            store.get(PARENT)['review_dispatch_claim'] = [review_claim()]
            return {'state': 'DISPATCHED'}

        with patch.object(task_advance, '_d6_snapshot', return_value=fixtures.d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=fixtures.PR):
            result = task_advance.advance(
                task_id=PARENT, store=store, pr_number=17,
                dispatch_review_call=dispatch, github_get=fixtures.green_linux_ci)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(result['codes'], [])
        self.assertEqual(result['acked'], [saved['event_id']])
        self.assertEqual(store.states(PARENT), ['ACKED'])

    def test_pass_stays_pending_until_a_review_is_durably_dispatched(self):
        for claims in ([], [review_claim(state='CLAIMED')], [review_claim(state='UNKNOWN')],
                       [review_claim(head=OLD_HEAD)]):
            with self.subTest(claims=claims):
                store = self.store(active_parent(review_dispatch_claim=claims))
                self.receipt_event(store, 'PASS')
                self.assertEqual(self.settle(store)['acked'], [])
                self.assertEqual(store.states(PARENT), ['PENDING'])

    def test_fail_is_acked_only_after_the_repair_returned_a_result(self):
        cases = (('DEVELOPER_RESPONDED', 'pr-17-ec2', 'DISPATCHED', True),
                 ('DEVELOPER_UNAVAILABLE', 'pr-17-ec2', 'DISPATCHED', False),
                 ('DEVELOPER_DISPATCHING', 'pr-17-ec2', 'DISPATCHED', False),
                 ('DEVELOPER_OUTCOME_UNKNOWN', 'pr-17-ec2', 'DISPATCHED', False),
                 ('DEVELOPER_RESPONDED', 'pr-17-ec2', 'CLAIMED', False),
                 ('DEVELOPER_RESPONDED', 'pr-17', 'DISPATCHED', False))
        for developer_state, family, claim_state, handled in cases:
            with self.subTest(developer=developer_state, family=family, state=claim_state):
                store = self.store(
                    active_parent(review_repair_claims=[
                        claim(state=claim_state, family=family)]),
                    task(REPAIR, developer_state=developer_state))
                saved = self.receipt_event(store, 'FAIL')
                result = self.settle(store)
                self.assertEqual(result['acked'], [saved['event_id']] if handled else [])
                self.assertEqual(store.states(PARENT),
                                 ['ACKED' if handled else 'PENDING'])

    def test_a_later_fail_is_not_answered_by_an_earlier_repair(self):
        store = self.store(
            active_parent(review_repair_claims=[claim(family='pr-17-ec2')]),
            task(REPAIR))
        first = self.receipt_event(store, 'FAIL')
        store.received_at = LATER_AT
        later = self.receipt_event(store, 'FAIL', digest_text='2')
        self.assertNotEqual(first['event_id'], later['event_id'])
        self.assertEqual(self.settle(store)['acked'], [first['event_id']])
        self.assertEqual(store.states(PARENT), ['ACKED', 'PENDING'])

    def test_a_later_pass_is_not_handled_by_an_earlier_review(self):
        store = self.store(active_parent(review_dispatch_claim=[review_claim()]))
        store.received_at = LATER_AT
        self.receipt_event(store, 'PASS')
        self.assertEqual(self.settle(store)['acked'], [])
        self.assertEqual(store.states(PARENT), ['PENDING'])

    def test_an_unproven_order_leaves_the_result_pending(self):
        for received_at, claimed_at in ((CLAIMED_AT, CLAIMED_AT), (None, CLAIMED_AT),
                                        (EVENT_AT, None), ('earlier', CLAIMED_AT)):
            for result, family in (('PASS', 'pr-17'), ('FAIL', 'pr-17-ec2')):
                with self.subTest(received=received_at, claimed=claimed_at, result=result):
                    review = dict(review_claim(), claimed_at=claimed_at)
                    repair = dict(claim(family=family), claimed_at=claimed_at)
                    store = self.store(
                        active_parent(review_dispatch_claim=[review],
                                      review_repair_claims=[repair]),
                        task(REPAIR))
                    store.received_at = received_at
                    self.receipt_event(store, result)
                    self.assertEqual(self.settle(store)['acked'], [])

    def test_a_result_stored_after_the_step_began_is_not_superseded(self):
        for source in ('EC2_REMOTE_TEST', 'GITHUB_REMOTE_TEST'):
            with self.subTest(source=source):
                began = parent(completion_events=[event(1, source, OLD_HEAD)])
                latest = parent(completion_events=[
                    event(1, source, OLD_HEAD), event(2, source, NEW_HEAD)])
                store = self.store(latest)
                result = task_advance._ack_consumed_events(
                    {'step': 'WAITING_CI', 'codes': []}, began, store, HEAD)
                self.assertEqual(result['acked'], [format(1, '032x')])
                self.assertEqual(store.states(PARENT), ['ACKED', 'PENDING'])

    def test_fail_without_a_repair_stays_pending_even_with_a_review_claim(self):
        store = self.store(active_parent(review_dispatch_claim=[review_claim()]))
        self.receipt_event(store, 'FAIL')
        self.assertEqual(self.settle(store)['acked'], [])

    def test_timeout_outcome_stays_pending_at_the_current_head(self):
        store = self.store(active_parent(review_dispatch_claim=[review_claim()]))
        outcome = {'result': 'TIMEOUT', 'code': 'SSH_TIMEOUT', 'executor_task': 'executor-1',
                   'sha': HEAD, 'modules': [], 'at': '2026-11-29T00:00:00.000000Z'}
        store.get(PARENT)['remote_test_outcomes'] = [outcome]
        active_pm_inbox.record_remote_test_outcome_event(store, PARENT, outcome, 0)
        self.assertEqual(self.settle(store)['acked'], [])
        self.assertEqual(store.states(PARENT), ['PENDING'])

    def test_outcome_without_a_commit_is_not_superseded_by_any_head(self):
        store = self.store(active_parent())
        outcome = {'result': 'UNKNOWN', 'code': 'RECEIPT_INVALID', 'executor_task': None,
                   'sha': None, 'modules': [], 'at': '2026-11-29T00:00:00.000000Z'}
        store.get(PARENT)['remote_test_outcomes'] = [outcome]
        active_pm_inbox.record_remote_test_outcome_event(store, PARENT, outcome, 0)
        self.assertEqual(self.settle(store)['acked'], [])
        self.assertEqual(store.states(PARENT), ['PENDING'])


class ReviewEventTests(AckCase):
    def completed(self, verdict):
        record, formal = fixtures.TaskAdvanceTests._completed_codex_review(None, verdict)
        record['completion_events'][0].update(state='PENDING', pm_session_id=SESSION)
        return record, formal

    def test_pass_is_acked_by_the_advance_that_records_completion_and_only_once(self):
        record, _formal = self.completed('PASS')
        store = self.store(record)
        event_id = record['completion_events'][0]['event_id']

        def complete(_args, *, store):
            store.get(PARENT)['completion'] = ready_completion()
            return 0

        with patch.object(task_advance, '_d6_snapshot', return_value=fixtures.d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=fixtures.PR):
            first = task_advance.advance(
                task_id=PARENT, store=store, pr_number=17,
                run_task_complete_call=complete, github_get=lambda _path: [])
            second = task_advance.advance(
                task_id=PARENT, store=store, pr_number=17, github_get=lambda _path: [])
        self.assertEqual(first['step'], 'RUN_TASK_COMPLETE')
        self.assertEqual(first['acked'], [event_id])
        self.assertEqual(second['step'], 'READY_FOR_INTEGRATION')
        self.assertEqual(second['acked'], [])
        self.assertNotIn('ACK_SKIPPED', second['codes'])
        self.assertEqual(len(store.ack_calls), 1)

    def test_pass_stays_pending_without_a_stored_completion_for_the_head(self):
        for completion in (None, ready_completion(head=OLD_HEAD),
                           ready_completion(stage='EXECUTOR_RESULT')):
            with self.subTest(completion=completion):
                record, formal = self.completed('PASS')
                if completion is not None:
                    record['completion'] = completion
                store = self.store(record)
                matched = {}
                task_advance._review_outcomes(record, [formal], None, matched=matched)
                self.assertEqual(list(matched.values()), [(17, 1, 'REVIEW_PASS')])
                self.assertEqual(self.settle(store, review_ids=matched)['acked'], [])

    def test_fail_stays_pending_so_a_later_repair_can_use_it(self):
        record, formal = self.completed('FAIL')
        record['review_repair_claims'] = [claim()]
        store = self.store(record, task(REPAIR))
        matched = {}
        task_advance._review_outcomes(record, [formal], None, matched=matched)
        self.assertEqual(list(matched.values()), [(17, 1, 'REVIEW_FAIL')])
        self.assertEqual(self.settle(store, review_ids=matched)['acked'], [])
        self.assertEqual(store.states(PARENT), ['PENDING'])

    def test_blocked_is_acked_only_after_a_newer_review_is_dispatched(self):
        event_id = review_result.verdict_event_id(
            PARENT, '2' * 32, HEAD, 1, 'REVIEW_BLOCKED', None)
        record = parent(review_dispatch_claim=[review_claim()], completion_events=[
            event(0, 'REVIEWER', event_id=event_id)])
        store = self.store(record)
        matched = {}
        task_advance._review_outcomes(
            record, record['review_dispatch_claim'], lambda _path: [], matched=matched)
        self.assertEqual(matched, {event_id: (17, 1, 'REVIEW_BLOCKED')})
        self.assertEqual(self.settle(store, review_ids=matched)['acked'], [])
        record['review_dispatch_claim'].append(review_claim(version=2))
        self.assertEqual(self.settle(store, review_ids=matched)['acked'], [event_id])

    def test_an_unproven_review_event_stays_pending(self):
        store = self.store(parent(completion=ready_completion(),
                                  completion_events=[event(1, 'REVIEWER')]))
        self.assertEqual(self.settle(store, review_ids={})['acked'], [])

    def test_an_unrecorded_d6_head_supersedes_nothing(self):
        self.assertEqual(task_advance._durable_head(fixtures.d6()), HEAD)
        self.assertIsNone(task_advance._durable_head(fixtures.d6(recorded=OLD_HEAD)))
        self.assertIsNone(task_advance._durable_head(None))
        self.assertIsNone(task_advance._durable_head(fixtures.d6(clean=False)))
        store = self.store(parent(completion_events=[event(1, 'REVIEWER', OLD_HEAD)]))
        self.assertEqual(self.settle(store, head=None)['acked'], [])


class RelatedTaskTests(AckCase):
    def publish(self, store, publish=None):
        dirty = dict(fixtures.d6(clean=False), branch='feature/task')
        with patch.object(task_advance, '_d6_snapshot', return_value=dirty), \
             patch.object(task_advance, '_publish_task', side_effect=publish or (
                 lambda *_args, **_kwargs: {'pr': 17, 'head': NEW_HEAD})):
            return task_advance.advance(task_id=PARENT, store=store,
                                        github_get=lambda _path: [])

    def repaired(self, repair):
        return self.store(parent(review_repair_claims=[claim()],
                                 completion_events=[event(1, 'REVIEWER')]), repair)

    def test_publish_consumes_the_repair_result(self):
        store = self.repaired(task(REPAIR, [event(2), event(3, source_sha=NEW_HEAD)]))
        result = self.publish(store)
        self.assertEqual(result['codes'], [])
        self.assertEqual(result['acked'],
                         [format(number, '032x') for number in (1, 2, 3)])
        self.assertEqual(store.states(PARENT), ['ACKED'])
        # The Developer result naming the new head is consumed too.
        self.assertEqual(store.states(REPAIR), ['ACKED', 'ACKED'])
        self.assertIn((format(3, '032x'), SESSION, REPAIR), store.ack_calls)

    def test_only_developer_results_of_a_consumed_repair_ignore_the_head(self):
        store = self.store(
            parent(published_pr={'pr': 17, 'head_sha': NEW_HEAD},
                   review_repair_claims=[claim()]),
            task(REPAIR, [event(2, 'HOST_WORKER', NEW_HEAD),
                          event(3, 'REVIEWER', NEW_HEAD),
                          event(4, 'EC2_REMOTE_TEST', NEW_HEAD),
                          event(5, 'HIGH_DEBUG', NEW_HEAD)]))
        self.settle(store, head=NEW_HEAD)
        self.assertEqual(store.states(REPAIR),
                         ['ACKED', 'PENDING', 'PENDING', 'PENDING'])

    def test_a_repair_claimed_on_the_published_head_stays_pending(self):
        store = self.store(
            parent(published_pr={'pr': 17, 'head_sha': NEW_HEAD},
                   review_repair_claims=[claim(head=NEW_HEAD)]),
            task(REPAIR, [event(2), event(3, source_sha=NEW_HEAD)]))
        self.assertEqual(self.settle(store, head=NEW_HEAD)['acked'], [])
        self.assertEqual(store.states(REPAIR), ['PENDING', 'PENDING'])

    def test_a_refused_publish_acks_nothing(self):
        store = self.repaired(task(REPAIR, [event(2)]))

        def refused(*_args, **_kwargs):
            raise task_advance._PublishRefusal('PUBLISH_PUSH_FAILED')

        result = self.publish(store, refused)
        self.assertEqual(result['codes'], ['PUBLISH_PUSH_FAILED'])
        self.assertEqual(store.ack_calls, [])

    def test_a_repair_without_a_consumed_result_stays_pending(self):
        for state in ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_DISPATCHING'):
            with self.subTest(state=state):
                store = self.repaired(task(REPAIR, [event(2)], developer_state=state))
                self.publish(store)
                self.assertEqual(store.states(REPAIR), ['PENDING'])

    def test_a_failed_claim_replaced_by_a_retry_is_settled(self):
        store = self.store(
            parent(published_pr={'pr': 17, 'head_sha': NEW_HEAD},
                   review_repair_claims=[claim(state='FAILED')]),
            task(REPAIR, [event(2)], developer_state='DEVELOPER_UNAVAILABLE'))
        self.settle(store, head=NEW_HEAD)
        self.assertEqual(store.states(REPAIR), ['ACKED'])

    def test_an_unpublished_head_settles_no_repair_task(self):
        store = self.store(
            parent(published_pr={'pr': 17, 'head_sha': HEAD},
                   review_repair_claims=[claim()]),
            task(REPAIR, [event(2)]))
        self.settle(store, head=NEW_HEAD)
        self.assertEqual(store.states(REPAIR), ['PENDING'])

    def test_a_published_correction_settles_the_earlier_tasks(self):
        store = self.store(
            parent(published_pr={'pr': 17, 'head_sha': NEW_HEAD}, continues=EARLIER),
            task(EARLIER, [event(2), event(3, source_sha=NEW_HEAD),
                           event(5, 'REVIEWER', NEW_HEAD)], continues=ROOT),
            task(ROOT, [event(4, 'REVIEWER', OLD_HEAD)]))
        result = self.settle(store, head=NEW_HEAD)
        self.assertEqual(result['codes'], [])
        self.assertEqual(store.states(EARLIER), ['ACKED', 'ACKED', 'PENDING'])
        self.assertEqual(store.states(ROOT), ['ACKED'])

    def test_a_continuation_takes_over_a_repair_task(self):
        store = self.store(
            parent(published_pr={'pr': 17, 'head_sha': NEW_HEAD},
                   review_repair_claims=[claim()]),
            task(REPAIR, [event(2)], developer_state='DEVELOPER_UNAVAILABLE'),
            task(SUCCESSOR, [event(3)], continues=REPAIR,
                 completion={'executor_task_id': 'executor-1'}))
        store.completion_d6_task_ids = lambda _executor: [PARENT, SUCCESSOR]
        self.settle(store, head=NEW_HEAD)
        self.assertEqual(store.states(REPAIR), ['ACKED'])
        self.assertEqual(store.states(SUCCESSOR), ['ACKED'])

    def test_a_merged_task_leaves_no_event_of_its_repair_or_earlier_tasks(self):
        for step in ('CLOSED', 'MERGED'):
            with self.subTest(step=step):
                store = self.store(
                    parent(continues=EARLIER,
                           review_repair_claims=[claim(state='UNKNOWN')],
                           completion_events=[event(1, 'EC2_REMOTE_TEST')]),
                    task(REPAIR, [event(2)]), task(EARLIER, [event(3, 'REVIEWER')]))
                result = self.settle(store, step=step)
                self.assertEqual(result['codes'], [])
                self.assertEqual([store.states(item) for item in (PARENT, REPAIR, EARLIER)],
                                 [['ACKED']] * 3)

    def test_a_failed_lineage_close_settles_no_related_task(self):
        store = self.store(parent(review_repair_claims=[claim()]),
                           task(REPAIR, [event(2)]))
        task_advance._ack_consumed_events(
            {'step': 'MERGED', 'codes': [], 'lineage': {'code': 'LINEAGE_CLOSE_FAILED'}},
            store.get(PARENT), store, HEAD)
        self.assertEqual(store.states(REPAIR), ['PENDING'])

    def lineage_store(self, root_state):
        def line(state):
            return {'lineage_id': ROOT, 'state': state}

        return self.store(
            parent(lineage=line('CLOSED'),
                   merge_attempt={'state': 'MERGED', 'pr': 17, 'head_sha': HEAD},
                   completion_events=[event(1, 'REVIEWER')]),
            task(ROOT, [event(2, 'REVIEWER', OLD_HEAD)], lineage=line(root_state),
                 review_repair_claims=[claim(repair=REPAIR)]),
            task(REPAIR, [event(3)]),
            task(SIBLING, [event(4)], lineage=line('DROPPED')),
            task(SUCCESSOR, [event(5)], lineage=line('OPEN')))

    def close(self, store):
        return task_advance._ack_merged_lineage(
            {'step': 'CLOSED', 'codes': [], 'acked': []}, store.get(PARENT), store)

    def test_a_closed_lineage_leaves_no_event_of_an_ended_member(self):
        store = self.lineage_store('CLOSED')
        first = self.close(store)
        self.assertEqual(first['codes'], [])
        self.assertEqual(sorted(first['acked']),
                         [format(number, '032x') for number in (1, 2, 3, 4)])
        self.assertEqual(store.states(SUCCESSOR), ['PENDING'])
        self.assertEqual(self.close(store)['acked'], [])

    def test_a_parked_root_keeps_the_other_members_pending(self):
        store = self.lineage_store('PARKED')
        self.close(store)
        self.assertEqual(store.states(PARENT), ['ACKED'])
        for task_id in (ROOT, REPAIR, SIBLING, SUCCESSOR):
            self.assertEqual(store.states(task_id), ['PENDING'])


class FailClosedTests(AckCase):
    def test_a_failed_ack_stays_pending_reports_and_can_be_repeated(self):
        store = self.store(
            parent(published_pr={'pr': 17, 'head_sha': NEW_HEAD},
                   review_repair_claims=[claim()]),
            task(REPAIR, [event(2)]))
        store.failing.add(format(2, '032x'))
        result = self.settle(store, head=NEW_HEAD)
        self.assertEqual(result['codes'], ['ACK_SKIPPED'])
        self.assertEqual(result['acked'], [])
        self.assertEqual(store.states(REPAIR), ['PENDING'])
        store.failing.clear()
        self.assertEqual(self.settle(store, head=NEW_HEAD)['acked'], [format(2, '032x')])
        self.assertEqual(self.settle(store, head=NEW_HEAD)['acked'], [])

    def test_an_unreadable_related_task_is_reported(self):
        for changes in ({'continues': EARLIER}, {'review_repair_claims': [claim()]}):
            with self.subTest(changes=changes):
                store = self.store(parent(
                    published_pr={'pr': 17, 'head_sha': NEW_HEAD}, **changes))
                self.assertEqual(self.settle(store, head=NEW_HEAD)['codes'],
                                 ['ACK_SKIPPED'])

    def test_other_pm_sessions_are_never_touched(self):
        foreign = 'pm-other-session'
        store = self.store(
            parent(continues=EARLIER, review_repair_claims=[claim()], completion_events=[
                event(1, pm_session_id=foreign)]),
            task(REPAIR, [event(2, pm_session_id=foreign)], pm_session_id=foreign),
            task(EARLIER, [event(3, pm_session_id=foreign)], pm_session_id=foreign))
        result = self.settle(store, step='MERGED')
        self.assertEqual(result['codes'], [])
        self.assertEqual(store.ack_calls, [])

    def test_event_content_is_unchanged_by_the_ack(self):
        stored = event(1, source_sha=OLD_HEAD, payload_sha256='d' * 64)
        before = dict(stored)
        store = self.store(parent(completion_events=[stored]))
        self.settle(store)
        self.assertEqual(stored, dict(before, state='ACKED'))


class RealStoreAckTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        self.cwd = home / 'repo'
        self.cwd.mkdir()
        config = home / 'claude-config'
        config.mkdir(mode=0o700)
        environment = patch.dict(os.environ, {
            'HOME': str(home), 'CLAUDE_CONFIG_DIR': str(config), 'PATH': '/usr/bin:/bin'})
        environment.start()
        self.addCleanup(environment.stop)
        self.native = str(uuid.uuid4())
        transcript = active_pm_inbox.claude_session_file(
            self.native, str(self.cwd), {'CLAUDE_CONFIG_DIR': str(config)})
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text('{}\n', encoding='utf-8')
        self.store = TaskStore(home / 'tasks')

    def test_a_closed_step_acks_the_stored_event_once(self):
        response = json.dumps({
            'schema_version': 1, 'summary': 'Active PM plan.',
            'developer_assignment': {
                'route': 'codex', 'risk': 'LOW', 'goal': 'Produce a proposal diff.',
                'acceptance': ['the proposal is recorded']}})
        record = task_submission_cli.run_task_record_pm(
            Namespace(stdin_json=True, pm_session_id=self.native,
                      pm_runtime='claude-code', pm_cwd=str(self.cwd)),
            store=self.store, return_record=True, input_stream=io.StringIO(json.dumps({
                'request': 'Add a bounded test.', 'response': response})))
        event_id = uuid.uuid4().hex
        self.store.record_completion_event(
            record['task_id'], event_id=event_id, run_id=record['run_id'],
            session_id='dev-test-session', source='DIRECT_D6_DEVELOPER',
            source_sha=HEAD, sequence=0, payload_sha256='b' * 64)

        def settle():
            return task_advance._ack_consumed_events(
                {'step': 'CLOSED', 'codes': []},
                self.store.get(record['task_id']), self.store, None)

        first = settle()
        self.assertEqual((first['acked'], first['codes']), ([event_id], []))
        self.assertEqual(
            self.store.get(record['task_id'])['completion_events'][0]['state'], 'ACKED')
        second = settle()
        self.assertEqual((second['acked'], second['codes']), ([], []))


if __name__ == '__main__':
    unittest.main()
