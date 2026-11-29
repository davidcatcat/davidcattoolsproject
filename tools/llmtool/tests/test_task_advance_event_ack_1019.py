"""#1019: task advance acknowledges completion events whose action is recorded.

Remote-test events are made by the real inbox producers. Most cases use an
in-memory store and a stand-in for the ack call; one case uses a real TaskStore
and the real ack. No provider, network or Git command is used.
"""

import copy
import hashlib
import io
import json
import os
import tempfile
import unittest
import uuid
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from llmtool import active_pm_inbox, review_result, task_advance, task_submission_cli
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, _json_bytes
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


HEAD = 'a' * 40
OLD = 'b' * 40
START = 'c' * 40
TASK = '1' * 32
REPAIR = '3' * 32
EARLIER = '4' * 32
ROOT = '5' * 32
REPLACED = '6' * 32
SESSION = 'pm-session'
EXECUTOR = 'executor-1'
MODULE = 'test_task_advance'


class Store:
    def __init__(self, *records):
        self.records = {record['task_id']: record for record in records}
        self.refused = set()

    def get(self, task_id):
        return copy.deepcopy(self.records[task_id])

    def record_completion_event(self, task_id, **event):
        saved = dict(event, task_id=task_id, state='PENDING',
                     pm_session_id=self.records[task_id]['pm_session_id'])
        self.records[task_id]['completion_events'].append(saved)
        return {'event': dict(saved), 'created': True}

    def states(self, task_id=TASK):
        return [event['state'] for event in self.records[task_id]['completion_events']]


def fake_ack(store, event_id, session_key, task_id=None):
    for key, record in store.records.items():
        if task_id not in (None, key) or record['pm_session_id'] != session_key:
            continue
        for event in record['completion_events']:
            if event['event_id'] == event_id and event_id not in store.refused:
                event['state'] = 'ACKED'
                return {'acknowledged_now': True}
    raise LLMToolError('completion event not acknowledged')


def event_id(number):
    return f'{number:032x}'


def event(number, source, source_sha):
    return {'event_id': event_id(number), 'source': source, 'source_sha': source_sha,
            'session_id': 'developer-session', 'state': 'PENDING'}


def task(task_id=TASK, **changes):
    record = {
        'task_id': task_id, 'run_id': '2' * 32, 'pm_session_id': SESSION,
        'developer': {'state': 'DEVELOPER_RESPONDED', 'source_sha': START},
        'completion': {'executor_task_id': EXECUTOR, 'state': 'WAITING_REVIEW',
                       'evidence': {'result': {'result_head': HEAD}}},
        'review_dispatch_claim': [], 'review_repair_claims': [],
        'completion_events': [], 'remote_test_receipts': [],
    }
    record.update(changes)
    return record


def repair_task(task_id=REPAIR, *, events=(), developer=None, **changes):
    developer = developer or {'state': 'DEVELOPER_RESPONDED', 'source_sha': OLD}
    return task(task_id, developer=developer, completion=None,
                completion_events=list(events), **changes)


def repair_claim(task_id=REPAIR, head=OLD, state='DISPATCHED'):
    return {'repair_task_id': task_id, 'head_sha': head, 'state': state}


def claim(version=1, head=HEAD, state='DISPATCHED'):
    return {'pr': 17, 'head_sha': head, 'version': version, 'state': state,
            'executor_task': EXECUTOR, 'reviewer_task': 'reviewer-1'}


def ready_completion(head=HEAD, reviewer='reviewer-1'):
    return {'executor_task_id': EXECUTOR, 'state': 'PM_EVIDENCE_READY',
            'reviewer_task_id': reviewer,
            'evidence': {'result': {'result_head': head},
                         'review_pr_ci': {'stage': 'READY'}}}


def d6(head=HEAD, recorded=None):
    return {'root': '/repo/task', 'task_id': EXECUTOR, 'result_head': head,
            'recorded_result_head': head if recorded is None else recorded, 'dirty': False}


def add_receipt(store, result, head=HEAD, task_id=TASK):
    receipt = {'task_id': task_id, 'run_id': store.records[task_id]['run_id'],
               'executor_task': EXECUTOR, 'pm_session': SESSION, 'source_sha': head,
               'result': result, 'modules': [MODULE]}
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    store.records[task_id]['remote_test_receipts'].append(receipt)
    with patch.object(task_submission_cli, '_active_pm_runtime', return_value=True):
        active_pm_inbox.record_remote_test_event(store, task_id, receipt)


def add_timeout(store, head=HEAD):
    outcome = {'result': 'TIMEOUT', 'code': 'SSH_TIMEOUT', 'executor_task': EXECUTOR,
               'sha': head, 'modules': [MODULE]}
    with patch.object(task_submission_cli, '_active_pm_runtime', return_value=True):
        active_pm_inbox.record_remote_test_outcome_event(store, TASK, outcome, 0)


# The verified D6 chain: the Task's own start and the starts of committed repairs.
APPLIED = (OLD, frozenset((OLD,)))
UNAPPLIED = (OLD, frozenset())


def run_ack(store, step='WAITING_REPAIR', *, snapshot=None, identities=None,
            applied=APPLIED, github_get=None, **result):
    value = dict({'step': step, 'codes': []}, **result)
    chain = ({'side_effect': applied} if isinstance(applied, Exception)
             else {'return_value': applied})
    with patch.object(task_advance.active_pm_inbox, 'ack', side_effect=fake_ack), \
            patch.object(task_advance, '_applied_answer_starts', **chain):
        return task_advance._ack_consumed_events(
            value, store.get(TASK), store, d6() if snapshot is None else snapshot,
            identities, github_get=github_get)


CONTRACT = 'd' * 64


def reviewed_claim(outcome, version=1, task_id=EARLIER, comment_id=0):
    """One claim of task_id on START and the event ID its verdict records.

    A PASS or FAIL claim is COMPLETED and holds its verdict text. A blocked
    review stays DISPATCHED and holds none.
    """
    run_id = '2' * 32
    value = claim(version=version, head=START)
    if outcome == 'REVIEW_BLOCKED':
        comment_id = None
    else:
        status = 'PASS' if outcome == 'REVIEW_PASS' else 'FAIL'
        lines = [
            f'<!-- activity: type=review_verdict actor=Codex target=PM status={status} -->',
            f'Verdict: {status} | Version: v{version} | HEAD: {START}',
            f'LLMTOOL-REVIEW-BINDING v1 task={task_id} run={run_id} '
            f'contract={CONTRACT} head={START}',
            'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT' if status == 'PASS'
            else 'Finding: the retry count is lost.']
        value.update(state='COMPLETED', updated_at='2026-11-28T00:00:00Z',
                     review_result={
                         'task_id': task_id, 'run_id': run_id,
                         'contract_digest': CONTRACT, 'head': START,
                         'verdict': status, 'review_text': '\n'.join(lines) + '\n'})
    identity = review_result.verdict_event_id(
        task_id, run_id, START, version, outcome, comment_id)
    return value, identity


def reviewed_correction(*reviews, **earlier_changes):
    """A correction from OLD over an earlier Task that was reviewed at START."""
    earlier = task(
        EARLIER, task_binding={'contract_digest': CONTRACT},
        developer={'state': 'DEVELOPER_RESPONDED', 'source_sha': 'e' * 40,
                   'provider_profile': 'claude'},
        review_dispatch_claim=[value for value, _identity in reviews],
        completion_events=[
            dict(event(1, 'REVIEWER', START), event_id=identity)
            for _value, identity in reviews],
        **earlier_changes)
    current = task(continues=EARLIER,
                   developer={'state': 'DEVELOPER_RESPONDED', 'source_sha': OLD})
    return Store(current, earlier)


class RemoteTestEventTests(unittest.TestCase):
    def test_pass_at_current_head_needs_a_formal_claim_in_either_order(self):
        for state in ('DISPATCHED', 'COMPLETED'):
            with self.subTest(state=state, order='event first'):
                store = Store(task())
                add_receipt(store, 'PASS')
                self.assertEqual(run_ack(store)['acked'], [])
                store.records[TASK]['review_dispatch_claim'] = [claim(state=state)]
                self.assertEqual(len(run_ack(store)['acked']), 1)
                self.assertEqual(store.states(), ['ACKED'])
            with self.subTest(state=state, order='claim first'):
                store = Store(task(review_dispatch_claim=[claim(state=state)]))
                add_receipt(store, 'PASS')
                self.assertEqual(len(run_ack(store)['acked']), 1)

    def test_pass_stays_pending_without_a_formal_claim_on_that_head(self):
        claims = {'claimed': claim(state='CLAIMED'), 'unknown': claim(state='UNKNOWN'),
                  'other head': claim(head=OLD), 'security': claim(version=91),
                  'ruling': dict(claim(), purpose='ruling')}
        for name, value in claims.items():
            with self.subTest(name):
                store = Store(task(review_dispatch_claim=[value]))
                add_receipt(store, 'PASS')
                self.assertEqual(run_ack(store)['acked'], [])
                self.assertEqual(store.states(), ['PENDING'])

    def test_failure_and_timeout_on_the_current_head_stay_pending(self):
        store = Store(task(review_dispatch_claim=[claim()],
                           review_repair_claims=[repair_claim(head=HEAD)]),
                      repair_task())
        add_receipt(store, 'FAIL')
        add_timeout(store)
        result = run_ack(store)
        self.assertEqual((result['acked'], result['codes']), ([], []))
        self.assertEqual(store.states(), ['PENDING', 'PENDING'])

    def test_failure_is_handled_when_a_repair_result_moved_the_head(self):
        store = Store(task(review_repair_claims=[repair_claim()]), repair_task())
        add_receipt(store, 'FAIL', OLD)
        add_timeout(store, OLD)
        self.assertEqual(len(run_ack(store)['acked']), 2)
        self.assertEqual(store.states(), ['ACKED', 'ACKED'])

    def test_failure_stays_pending_without_a_repair_result(self):
        unchanged = {'state': 'BLOCKED', 'error_code': 'CLAUDE_NO_CHANGES',
                     'source_sha': OLD}
        cases = {
            'no repair claim': Store(task()),
            'repair answered without a change': Store(
                task(review_repair_claims=[repair_claim()]),
                repair_task(developer=unchanged)),
            'repair outcome unknown': Store(
                task(review_repair_claims=[repair_claim(state='UNKNOWN')]),
                repair_task()),
        }
        for name, store in cases.items():
            with self.subTest(name):
                add_receipt(store, 'FAIL', OLD)
                self.assertEqual(run_ack(store)['acked'], [])
                self.assertEqual(store.states(), ['PENDING'])

    def test_a_head_move_not_made_by_the_repair_result_keeps_its_events(self):
        # For example a clean main merge over an answer that was never committed.
        for name, applied, codes in (
                ('not committed', UNAPPLIED, []),
                ('not verifiable', LLMToolError('chain refused'), ['ACK_SKIPPED'])):
            with self.subTest(name):
                store = Store(task(review_repair_claims=[repair_claim()]),
                              repair_task(events=[event(1, 'DIRECT_D6_DEVELOPER', OLD)]))
                add_receipt(store, 'FAIL', OLD)
                result = run_ack(store, applied=applied)
                self.assertEqual((result['acked'], result['codes']), ([], codes))
                self.assertEqual(store.states(), ['PENDING'])
                self.assertEqual(store.states(REPAIR), ['PENDING'])

    def test_the_chain_is_not_read_when_no_event_depends_on_it(self):
        store = Store(task(review_repair_claims=[repair_claim()]), repair_task())
        result = run_ack(store, applied=LLMToolError('must not be read'))
        self.assertEqual((result['acked'], result['codes']), ([], []))

    def test_an_unrecorded_head_move_acknowledges_nothing(self):
        store = Store(task(review_repair_claims=[repair_claim()]), repair_task())
        add_receipt(store, 'FAIL', OLD)
        store.records[TASK]['completion_events'].append(event(9, 'REVIEWER', OLD))
        for snapshot in (d6(HEAD, recorded=OLD), dict(d6(), dirty=True)):
            with self.subTest(snapshot=snapshot):
                self.assertEqual(run_ack(store, snapshot=snapshot)['acked'], [])
        self.assertEqual(store.states(), ['PENDING', 'PENDING'])


class ReviewEventTests(unittest.TestCase):
    @staticmethod
    def store(claims, count=1, **changes):
        return Store(task(review_dispatch_claim=claims, completion_events=[
            event(number, 'REVIEWER', HEAD) for number in range(1, count + 1)], **changes))

    def test_pass_is_handled_only_once_completion_recorded_the_head(self):
        identities = {event_id(1): (HEAD, 1, 'REVIEW_PASS')}
        store = self.store([claim()])
        self.assertEqual(run_ack(store, identities=identities)['acked'], [])
        store.records[TASK]['completion'] = ready_completion(OLD)
        self.assertEqual(run_ack(store, identities=identities)['acked'], [])
        store.records[TASK]['completion'] = ready_completion()
        self.assertEqual(run_ack(store, identities=identities)['acked'], [event_id(1)])

    def test_a_later_pass_is_not_handled_by_an_earlier_completion(self):
        identities = {event_id(1): (HEAD, 1, 'REVIEW_PASS'),
                      event_id(2): (HEAD, 2, 'REVIEW_PASS')}
        for name, reviewer in (('same Reviewer Task', 'reviewer-1'),
                               ('other Reviewer Task', 'reviewer-2')):
            with self.subTest(name):
                store = self.store(
                    [claim(), dict(claim(version=2), reviewer_task=reviewer)],
                    count=2, completion=ready_completion())
                run_ack(store, identities=identities)
                self.assertEqual(store.states()[1], 'PENDING')

    def test_a_pass_after_a_failure_is_handled_by_its_completion(self):
        store = self.store([claim(), claim(version=2)], count=2,
                           completion=ready_completion())
        identities = {event_id(1): (HEAD, 1, 'REVIEW_FAIL'),
                      event_id(2): (HEAD, 2, 'REVIEW_PASS')}
        self.assertEqual(run_ack(store, identities=identities)['acked'],
                         [event_id(1), event_id(2)])

    def test_a_pass_needs_the_completion_of_its_reviewer_task(self):
        store = self.store([claim()], completion=ready_completion(reviewer='reviewer-2'))
        identities = {event_id(1): (HEAD, 1, 'REVIEW_PASS')}
        self.assertEqual(run_ack(store, identities=identities)['acked'], [])

    def test_newest_failure_stays_pending_while_its_repair_runs(self):
        store = self.store([claim()], review_repair_claims=[repair_claim(head=HEAD)])
        result = run_ack(store, identities={event_id(1): (HEAD, 1, 'REVIEW_FAIL')})
        self.assertEqual(result['acked'], [])
        self.assertEqual(store.states(), ['PENDING'])

    def test_blocked_review_is_handled_by_a_newer_dispatched_claim(self):
        identities = {event_id(1): (HEAD, 1, 'REVIEW_BLOCKED')}
        store = self.store([claim()])
        self.assertEqual(run_ack(store, identities=identities)['acked'], [])
        store.records[TASK]['review_dispatch_claim'].append(claim(version=2))
        self.assertEqual(run_ack(store, identities=identities)['acked'], [event_id(1)])

    def test_failure_is_superseded_only_by_a_newer_recorded_verdict(self):
        claims = [claim(), claim(version=2)]
        first = {event_id(1): (HEAD, 1, 'REVIEW_FAIL')}
        store = self.store(claims)
        self.assertEqual(run_ack(store, identities=first)['acked'], [])
        for outcome, expected in (('REVIEW_BLOCKED', []), ('REVIEW_FAIL', [event_id(1)])):
            with self.subTest(outcome=outcome):
                store = self.store(claims, count=2)
                identities = dict(first, **{event_id(2): (HEAD, 2, outcome)})
                self.assertEqual(
                    run_ack(store, identities=identities)['acked'], expected)
                self.assertEqual(store.states()[1], 'PENDING')

    @staticmethod
    def moved_failure(**changes):
        """A review FAIL on a head the Task has since moved away from."""
        changes.setdefault('review_dispatch_claim', [claim(head=OLD)])
        return task(completion_events=[event(1, 'REVIEWER', OLD)], **changes)

    def test_a_head_move_alone_keeps_an_unresolved_failure(self):
        failed = {event_id(1): (OLD, 1, 'REVIEW_FAIL')}
        unchanged = {'state': 'BLOCKED', 'error_code': 'CLAUDE_NO_CHANGES',
                     'source_sha': OLD}
        repair = {'review_repair_claims': [repair_claim()]}
        cases = (
            ('no repair', Store(self.moved_failure()), APPLIED, []),
            # For example only a clean main merge moved the recorded head.
            ('answer not applied', Store(self.moved_failure(**repair), repair_task()),
             UNAPPLIED, []),
            ('answered without a change', Store(
                self.moved_failure(**repair), repair_task(developer=unchanged)),
             APPLIED, []),
            ('chain not verifiable', Store(self.moved_failure(**repair), repair_task()),
             LLMToolError('chain refused'), ['ACK_SKIPPED']),
        )
        for name, store, applied, codes in cases:
            with self.subTest(name):
                result = run_ack(store, identities=failed, applied=applied)
                self.assertEqual((result['acked'], result['codes']), ([], codes))
                self.assertEqual(store.states(), ['PENDING'])

    def test_a_moved_failure_needs_its_identity_on_a_formal_claim(self):
        failed = (OLD, 1, 'REVIEW_FAIL')
        cases = (
            ('unrecognised event', [claim(head=OLD)], None),
            ('other version', [claim(head=OLD)], (OLD, 2, 'REVIEW_FAIL')),
            ('other head', [claim(head=OLD)], (HEAD, 1, 'REVIEW_FAIL')),
            ('claim on another head', [claim()], failed),
            ('claim not dispatched', [claim(head=OLD, state='UNKNOWN')], failed),
        )
        for name, claims, identity in cases:
            with self.subTest(name):
                store = Store(self.moved_failure(
                    review_dispatch_claim=claims,
                    review_repair_claims=[repair_claim()]), repair_task())
                identities = {} if identity is None else {event_id(1): identity}
                self.assertEqual(run_ack(store, identities=identities)['acked'], [])
                self.assertEqual(store.states(), ['PENDING'])

    def test_an_applied_review_repair_handles_the_failure_without_its_own_event(self):
        store = Store(self.moved_failure(review_repair_claims=[repair_claim()]),
                      repair_task())
        result = run_ack(store, identities={event_id(1): (OLD, 1, 'REVIEW_FAIL')})
        self.assertEqual((result['acked'], result['codes']), ([event_id(1)], []))

    def test_a_continuation_repair_handles_the_failure_only_once_applied(self):
        identities = {event_id(1): (OLD, 1, 'REVIEW_FAIL')}
        member = repair_task()
        store = Store(self.moved_failure(), member)
        with patch.object(task_submission_cli, '_continuation_repair_members',
                          return_value=[member]):
            self.assertEqual(run_ack(store, identities=identities,
                                     applied=UNAPPLIED)['acked'], [])
            self.assertEqual(run_ack(store, identities=identities)['acked'],
                             [event_id(1)])

    def test_a_moved_pass_or_blocked_review_needs_no_repair(self):
        for outcome in ('REVIEW_PASS', 'REVIEW_BLOCKED'):
            with self.subTest(outcome=outcome):
                store = Store(self.moved_failure())
                result = run_ack(store, identities={event_id(1): (OLD, 1, outcome)})
                self.assertEqual(result['acked'], [event_id(1)])

    def test_a_moved_failure_is_superseded_by_a_newer_recorded_verdict(self):
        store = Store(task(
            review_dispatch_claim=[claim(head=OLD), claim(version=2, head=OLD)],
            completion_events=[event(1, 'REVIEWER', OLD), event(2, 'REVIEWER', OLD)]))
        identities = {event_id(1): (OLD, 1, 'REVIEW_FAIL'),
                      event_id(2): (OLD, 2, 'REVIEW_FAIL')}
        self.assertEqual(run_ack(store, identities=identities)['acked'], [event_id(1)])
        self.assertEqual(store.states(), ['ACKED', 'PENDING'])

    def test_advance_passes_review_identities_to_a_moved_failure(self):
        store = Store(self.moved_failure(review_repair_claims=[repair_claim()]),
                      repair_task())
        outcomes = task_advance._ReviewOutcomes()
        outcomes.identities[event_id(1)] = (OLD, 1, 'REVIEW_FAIL')
        pr = {'number': 17, 'head': {'sha': HEAD}, 'merged': False}
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                patch.object(task_advance, '_pr_snapshot', return_value=pr), \
                patch.object(task_advance, '_review_outcomes', return_value=outcomes), \
                patch.object(task_advance, 'decide', return_value='WAITING_REPAIR'), \
                patch.object(task_advance, '_applied_answer_starts',
                             return_value=APPLIED), \
                patch.object(task_advance.active_pm_inbox, 'ack', side_effect=fake_ack):
            result = task_advance.advance(
                task_id=TASK, store=store, pr_number=17, github_get=lambda _path: [])
        self.assertEqual(result['step'], 'WAITING_REPAIR')
        self.assertEqual(result['acked'], [event_id(1)])

    def test_review_outcomes_name_the_recognised_event(self):
        record = task(review_dispatch_claim=[claim()])
        blocked = review_result.verdict_event_id(
            TASK, record['run_id'], HEAD, 1, 'REVIEW_BLOCKED', None)
        record['completion_events'] = [
            dict(event(1, 'REVIEWER', HEAD), event_id=blocked)]
        outcomes = task_advance._review_outcomes(record, [claim()], lambda _path: [])
        self.assertEqual(outcomes.identities, {blocked: (HEAD, 1, 'REVIEW_BLOCKED')})

    def test_advance_acks_a_pass_in_the_step_that_completes_the_task(self):
        store = self.store([claim()])
        outcomes = task_advance._ReviewOutcomes()
        outcomes.append({'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                         'outcome': 'REVIEW_PASS'})
        outcomes.identities[event_id(1)] = (HEAD, 1, 'REVIEW_PASS')

        def complete(_args, **_kwargs):
            store.records[TASK]['completion'] = ready_completion()
            print('{}')
            return 0

        pr = {'number': 17, 'head': {'sha': HEAD}, 'merged': False}
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                patch.object(task_advance, '_pr_snapshot', return_value=pr), \
                patch.object(task_advance, '_review_outcomes', return_value=outcomes), \
                patch.object(task_advance.active_pm_inbox, 'ack', side_effect=fake_ack):
            result = task_advance.advance(
                task_id=TASK, store=store, pr_number=17, github_get=lambda _path: [],
                run_task_complete_call=complete)
        self.assertEqual(result['step'], 'RUN_TASK_COMPLETE')
        self.assertEqual(result['acked'], [event_id(1)])


class LineageEventTests(unittest.TestCase):
    def test_consumed_repair_events_are_acked_after_the_head_moved(self):
        store = Store(
            task(review_repair_claims=[
                repair_claim(REPLACED, state='FAILED'), repair_claim()]),
            repair_task(events=[event(1, 'DIRECT_D6_DEVELOPER', OLD),
                                event(2, 'GITHUB', OLD)]),
            repair_task(REPLACED, events=[event(3, 'DIRECT_D6_DEVELOPER', OLD)]))
        self.assertEqual(run_ack(store, snapshot=d6(OLD))['acked'], [])
        self.assertEqual(run_ack(store)['acked'], [event_id(1), event_id(3)])
        self.assertEqual(store.states(REPAIR), ['ACKED', 'PENDING'])

    def test_a_continuation_repair_on_this_d6_is_consumed(self):
        member = repair_task(events=[event(1, 'DIRECT_D6_DEVELOPER', OLD)])
        store = Store(task(), member)
        add_receipt(store, 'FAIL', OLD)
        with patch.object(task_submission_cli, '_continuation_repair_members',
                          return_value=[member]):
            self.assertEqual(len(run_ack(store)['acked']), 2)

    @staticmethod
    def correction(earlier_changes=None, **changes):
        earlier = task(EARLIER, completion_events=[
            event(1, 'REVIEWER', OLD), event(2, 'EC2_REMOTE_TEST', OLD),
            event(3, 'REVIEWER', HEAD), event(4, 'GITHUB', OLD)],
            **(earlier_changes or {}))
        current = task(continues=EARLIER,
                       developer={'state': 'DEVELOPER_RESPONDED', 'source_sha': OLD},
                       **changes)
        return Store(current, earlier)

    def test_a_correction_takes_over_once_its_answer_moved_the_head(self):
        store = self.correction()
        self.assertEqual(run_ack(store, snapshot=d6(OLD))['acked'], [])
        self.assertEqual(run_ack(store)['acked'], [event_id(1), event_id(2)])
        self.assertEqual(store.states(EARLIER),
                         ['ACKED', 'ACKED', 'PENDING', 'PENDING'])

    def test_a_correction_keeps_failures_on_a_head_it_did_not_repair(self):
        # The head moved past START, but not by a verified result from START.
        earlier = task(EARLIER, completion_events=[
            event(1, 'REVIEWER', START), event(2, 'EC2_REMOTE_TEST', START),
            event(3, 'DIRECT_D6_DEVELOPER', START)])
        current = task(continues=EARLIER,
                       developer={'state': 'DEVELOPER_RESPONDED', 'source_sha': OLD})
        store = Store(current, earlier)
        self.assertEqual(run_ack(store)['acked'], [event_id(3)])
        self.assertEqual(store.states(EARLIER), ['PENDING', 'PENDING', 'ACKED'])

    def test_a_correction_acks_an_earlier_pass_or_blocked_review_on_an_older_head(self):
        for outcome in ('REVIEW_PASS', 'REVIEW_BLOCKED'):
            with self.subTest(outcome=outcome):
                review = reviewed_claim(outcome)
                store = reviewed_correction(review)
                result = run_ack(store, applied=UNAPPLIED, github_get=lambda _path: [])
                self.assertEqual((result['acked'], result['codes']), ([review[1]], []))
                self.assertEqual(store.states(EARLIER), ['ACKED'])
                again = run_ack(store, applied=UNAPPLIED, github_get=lambda _path: [])
                self.assertEqual((again['acked'], again['codes']), ([], []))

    def test_a_correction_keeps_an_earlier_unresolved_or_unknown_review(self):
        other_task = reviewed_claim('REVIEW_PASS', task_id=TASK)[1]
        passed = reviewed_claim('REVIEW_PASS')[0]
        cases = {
            'unresolved failure': reviewed_claim('REVIEW_FAIL'),
            'unknown event': (passed, event_id(7)),
            'identity of another Task': (passed, other_task),
        }
        for name, review in cases.items():
            with self.subTest(name):
                store = reviewed_correction(review)
                # No posted copy of the verdict names the event either.
                with patch.object(task_advance, '_verified_posted_verdict_id',
                                  return_value=None):
                    result = run_ack(store, applied=UNAPPLIED,
                                     github_get=lambda _path: [])
                self.assertEqual((result['acked'], result['codes']), ([], []))
                self.assertEqual(store.states(EARLIER), ['PENDING'])

    def test_a_newer_recorded_verdict_supersedes_an_earlier_failure(self):
        first = reviewed_claim('REVIEW_FAIL')
        second = reviewed_claim('REVIEW_FAIL', version=2)
        store = reviewed_correction(first, second)
        self.assertEqual(run_ack(store, applied=UNAPPLIED)['acked'], [first[1]])
        self.assertEqual(store.states(EARLIER), ['ACKED', 'PENDING'])

    def test_an_earlier_pass_needs_a_verified_correction_of_this_session(self):
        review = reviewed_claim('REVIEW_PASS')
        for name, applied, changes, codes in (
                ('not committed', (None, frozenset()), {}, []),
                ('not verifiable', LLMToolError('chain refused'), {}, ['ACK_SKIPPED']),
                ('other PM session', UNAPPLIED, {'pm_session_id': 'pm-other'}, [])):
            with self.subTest(name):
                store = reviewed_correction(review, **changes)
                result = run_ack(store, applied=applied)
                self.assertEqual((result['acked'], result['codes']), ([], codes))
                self.assertEqual(store.states(EARLIER), ['PENDING'])

    def test_an_unreadable_earlier_verdict_is_reported_and_read_once(self):
        store = reviewed_correction(reviewed_claim('REVIEW_BLOCKED'),
                                    reviewed_claim('REVIEW_BLOCKED', version=2))
        reads = []

        def unavailable(path):
            reads.append(path)
            raise LLMToolError('read refused')

        result = run_ack(store, applied=UNAPPLIED, github_get=unavailable)
        self.assertEqual((result['acked'], result['codes']), ([], ['ACK_SKIPPED']))
        self.assertEqual(store.states(EARLIER), ['PENDING', 'PENDING'])
        self.assertEqual(len(reads), 1)

    def test_advance_reads_review_identities_from_the_earlier_task(self):
        pr = {'number': 17, 'head': {'sha': HEAD}, 'merged': False}
        for name, outcome, comment_id in (
                ('stored verdict', 'REVIEW_PASS', 0),
                ('posted comment', 'REVIEW_PASS', 77),
                ('blocked review', 'REVIEW_BLOCKED', None)):
            with self.subTest(name):
                review = reviewed_claim(outcome, comment_id=comment_id)
                store = reviewed_correction(review)

                def get(_path):
                    return []

                with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                        patch.object(task_advance, '_pr_snapshot', return_value=pr), \
                        patch.object(task_advance, 'decide',
                                     return_value='WAITING_REPAIR'), \
                        patch.object(task_advance, '_applied_answer_starts',
                                     return_value=UNAPPLIED), \
                        patch.object(task_advance, '_verified_posted_verdict_id',
                                     return_value=77) as posted, \
                        patch.object(task_advance.active_pm_inbox, 'ack',
                                     side_effect=fake_ack):
                    result = task_advance.advance(
                        task_id=TASK, store=store, pr_number=17, github_get=get)
                self.assertEqual(result['step'], 'WAITING_REPAIR')
                self.assertEqual(result['acked'], [review[1]])
                self.assertEqual(store.states(EARLIER), ['ACKED'])
                if comment_id == 77:
                    posted.assert_called_once()
                    self.assertEqual(posted.call_args.args[0]['task_id'], EARLIER)
                    self.assertIs(posted.call_args.args[2], get)
                else:
                    posted.assert_not_called()

    def test_an_unapplied_correction_takes_nothing_over(self):
        store = self.correction()
        for applied, codes in (((None, frozenset()), []),
                               (LLMToolError('chain refused'), ['ACK_SKIPPED'])):
            with self.subTest(codes=codes):
                result = run_ack(store, applied=applied)
                self.assertEqual((result['acked'], result['codes']), ([], codes))
        self.assertEqual(store.states(EARLIER), ['PENDING'] * 4)

    def test_an_earlier_task_with_another_pr_and_d6_is_not_taken_over(self):
        store = self.correction(
            {'completion': {'executor_task_id': 'executor-2'},
             'published_pr': {'pr': 16}}, published_pr={'pr': 17})
        for step in ('WAITING_REPAIR', 'CLOSED'):
            with self.subTest(step=step):
                self.assertEqual(run_ack(store, step)['acked'], [])
        self.assertEqual(store.states(EARLIER), ['PENDING'] * 4)

    def stacked(self, result_head=OLD, state='PM_RETURNED'):
        """A correction with its own PR and D6 over an earlier published Task."""
        return self.correction(
            {'developer': {'state': 'DEVELOPER_RESPONDED', 'source_sha': START,
                           'write_paths': ['a.py']},
             'completion': {'executor_task_id': 'executor-2', 'state': state,
                            'evidence': {'result': {'result_head': result_head}}},
             'published_pr': {'pr': 16}}, published_pr={'pr': 17})

    def test_a_correction_from_the_result_head_takes_over_across_prs(self):
        for state in ('PM_RETURNED', 'PM_EVIDENCE_READY'):
            with self.subTest(state=state):
                store = self.stacked(state=state)
                self.assertEqual(run_ack(store, snapshot=d6(OLD))['acked'], [])
                self.assertEqual(run_ack(store)['acked'], [event_id(1), event_id(2)])
                self.assertEqual(store.states(EARLIER),
                                 ['ACKED', 'ACKED', 'PENDING', 'PENDING'])
                self.assertEqual(run_ack(store, 'CLOSED')['acked'],
                                 [event_id(3), event_id(4)])
                self.assertEqual(store.states(EARLIER), ['ACKED'] * 4)

    def test_another_pr_without_a_verified_result_head_link_is_not_taken_over(self):
        for name, changes in (('other result head', {'result_head': START}),
                              ('result not returned', {'state': 'WAITING_REVIEW'})):
            for step in ('WAITING_REPAIR', 'CLOSED'):
                with self.subTest(name, step=step):
                    store = self.stacked(**changes)
                    self.assertEqual(run_ack(store, step)['acked'], [])
                    self.assertEqual(store.states(EARLIER), ['PENDING'] * 4)

    def test_a_merged_close_leaves_no_event_of_the_lineage_pending(self):
        for step, changes in (('CLOSED', {}),
                              ('MERGED', {'merge_attempt': {'state': 'MERGED'}})):
            with self.subTest(step=step):
                store = self.correction(
                    review_repair_claims=[repair_claim(head=HEAD, state='UNKNOWN')],
                    **changes)
                store.records[REPAIR] = repair_task(
                    events=[event(5, 'DIRECT_D6_DEVELOPER', OLD)])
                store.records[TASK]['completion_events'] = [event(6, 'REVIEWER', HEAD)]
                result = run_ack(store, step)
                self.assertEqual(len(result['acked']), 6)
                for task_id in (TASK, EARLIER, REPAIR):
                    self.assertEqual(set(store.states(task_id)), {'ACKED'})

    def test_merged_without_a_recorded_merge_attempt_does_not_close(self):
        store = Store(task(completion_events=[event(1, 'REVIEWER', HEAD)]))
        self.assertEqual(run_ack(store, 'MERGED')['acked'], [])
        self.assertEqual(store.states(), ['PENDING'])

    def test_a_rolled_up_root_is_closed_with_its_child(self):
        for state, expected in (('FAILED_FINAL', []), ('CLOSED', [event_id(1)])):
            with self.subTest(state=state):
                store = Store(task(), task(ROOT, completion_events=[
                    event(1, 'REVIEWER', HEAD)]))
                result = run_ack(store, 'CLOSED', lineage={
                    'root': {'task_id': ROOT, 'state': state}})
                self.assertEqual(result['acked'], expected)


class AppliedAnswerTests(unittest.TestCase):
    """The chain reader, with the D6 and main-commit collectors stood in."""

    @staticmethod
    def read(segments, result_head=HEAD):
        record = task(
            task_binding={'contract_digest': 'd' * 64},
            developer={'state': 'DEVELOPER_RESPONDED', 'source_sha': START,
                       'provider_profile': 'agy', 'write_paths': ['a.py'],
                       'artifact': 'diff', 'artifact_sha256': 'e' * 64})
        record['completion']['evidence'].update(
            root='/repo/task', common_dir='/repo/.git', branch='task')
        completion = task_advance.task_completion
        with patch.object(completion, 'read_authenticated_main_sha',
                          return_value='f' * 40), \
                patch.object(completion, 'ensure_main_commit', return_value=True), \
                patch.object(task_submission_cli, '_completion_repair_artifact_segments',
                             return_value=segments), \
                patch.object(task_submission_cli, '_stacked_chain', return_value=None), \
                patch.object(completion, 'collect_executor_result',
                             return_value={'result_head': result_head}):
            return task_advance._applied_answer_starts(record, Store(record), HEAD)

    def test_only_repair_segments_of_the_verified_chain_moved_the_head(self):
        own = ('diff', 'e' * 64, START, OLD)
        repair = ('diff', 'e' * 64, OLD, HEAD)
        self.assertEqual(self.read([own, repair]), (START, frozenset((OLD,))))
        self.assertEqual(self.read(None), (START, frozenset()))

    def test_a_chain_ending_at_another_head_is_refused(self):
        with self.assertRaises(LLMToolError):
            self.read(None, result_head=OLD)


class FailClosedTests(unittest.TestCase):
    def test_another_pm_sessions_events_are_never_touched(self):
        store = Store(task(review_repair_claims=[repair_claim()]),
                      repair_task(events=[event(1, 'DIRECT_D6_DEVELOPER', OLD)],
                                  pm_session_id='pm-other'))
        self.assertEqual(run_ack(store, 'CLOSED')['acked'], [])
        self.assertEqual(store.states(REPAIR), ['PENDING'])

    def test_a_failed_ack_is_reported_and_a_repeat_is_idempotent(self):
        store = Store(task(completion_events=[event(1, 'DIRECT_D6_DEVELOPER', OLD)]))
        before = copy.deepcopy(store.records[TASK]['completion_events'][0])
        store.refused.add(event_id(1))
        failed = run_ack(store)
        self.assertEqual((failed['step'], failed['acked'], failed['codes']),
                         ('WAITING_REPAIR', [], ['ACK_SKIPPED']))
        self.assertEqual(store.records[TASK]['completion_events'], [before])
        store.refused.clear()
        self.assertEqual(run_ack(store)['acked'], [event_id(1)])
        self.assertEqual(store.records[TASK]['completion_events'],
                         [dict(before, state='ACKED')])
        again = run_ack(store)
        self.assertEqual((again['acked'], again['codes']), ([], []))

    def test_an_unreadable_repair_record_is_reported(self):
        store = Store(task(review_repair_claims=[repair_claim()]))
        add_receipt(store, 'FAIL', OLD)
        result = run_ack(store)
        self.assertEqual((result['acked'], result['codes']), ([], ['ACK_SKIPPED']))
        self.assertEqual(store.states(), ['PENDING'])


class RealStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.cwd = self.home / 'repo'
        self.cwd.mkdir()
        self.config = self.home / 'claude-config'
        self.config.mkdir(mode=0o700)
        environment = patch.dict(os.environ, {
            'HOME': str(self.home), 'CLAUDE_CONFIG_DIR': str(self.config),
            'PATH': '/usr/bin:/bin'})
        environment.start()
        self.addCleanup(environment.stop)
        self.store = TaskStore(self.home / 'tasks')

    def test_a_superseded_event_is_acked_on_disk_and_a_current_one_stays(self):
        native = str(uuid.uuid4())
        transcript = active_pm_inbox.claude_session_file(
            native, str(self.cwd), {'CLAUDE_CONFIG_DIR': str(self.config)})
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text('{}\n', encoding='utf-8')
        response = json.dumps({
            'schema_version': 1, 'summary': 'Active PM plan.',
            'developer_assignment': {
                'route': 'codex', 'risk': 'LOW', 'goal': 'Produce a proposal diff.',
                'acceptance': ['the proposal is recorded']}})
        record = task_submission_cli.run_task_record_pm(
            Namespace(stdin_json=True, pm_session_id=native, pm_runtime='claude-code',
                      pm_cwd=str(self.cwd)),
            store=self.store, return_record=True,
            input_stream=io.StringIO(json.dumps({
                'request': 'Add a bounded test.', 'response': response})))
        for sequence, source_sha in enumerate((OLD, HEAD)):
            self.store.record_completion_event(
                record['task_id'], event_id=event_id(sequence + 1),
                run_id=record['run_id'], session_id='dev-test-session',
                source='DIRECT_D6_DEVELOPER', source_sha=source_sha,
                sequence=sequence, payload_sha256='d' * 64)

        result = task_advance._ack_consumed_events(
            {'step': 'WAITING_REPAIR', 'codes': []}, record, self.store, d6())

        self.assertEqual((result['acked'], result['codes']), ([event_id(1)], []))
        stored = self.store.get(record['task_id'])['completion_events']
        self.assertEqual([item['state'] for item in stored], ['ACKED', 'PENDING'])


if __name__ == '__main__':
    unittest.main()
