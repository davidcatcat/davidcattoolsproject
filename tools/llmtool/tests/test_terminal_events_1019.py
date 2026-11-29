"""#1019: ended Developer runs and UNKNOWN review claims become PM inbox events.

Offline only: a real isolated TaskStore and record-pm Tasks, with the fixture of
test_idle_route_reminder. A state that needs a long writer flow (a lineage end,
a repair claim, a successor link, an invalid commit) is injected into the record
that is read. Synthetic test data only; no credential-shaped strings are used.
"""

import contextlib
import hashlib
import unittest
import uuid
from unittest.mock import patch

from llmtool import active_pm_inbox, task_submission_cli, worker_dispatch
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore
import test_idle_route_reminder as fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


SOURCE = 'a' * 40
HEAD = 'c' * 40
STAMP = '2026-11-29T00:00:00Z'
# state -> (provider profile, error code)
TERMINAL = {
    'BLOCKED': ('agy', 'AGY_BLOCKED'),
    'DEVELOPER_UNAVAILABLE': ('codex', 'CODEX_UNAVAILABLE'),
    'DEVELOPER_OUTPUT_REJECTED': ('codex', 'DEVELOPER_OUTPUT_INVALID_DIFF'),
    'DEVELOPER_OUTCOME_UNKNOWN': ('codex', 'CODEX_CHILD_NOT_RUNNING'),
}


class _TerminalCase(fixture._Case):
    def _ended_task(self, state='DEVELOPER_UNAVAILABLE', *, session=None):
        profile, error_code = TERMINAL[state]
        task_id, developer = self._pending_task(profile, session=session)
        running = self._dispatch(task_id, developer)
        ended = dict(running, state=state, error_code=error_code)
        self._write_developer(task_id, ended)
        return task_id, ended

    def _stored(self, task_id):
        return self.store.get(task_id).get('completion_events', [])

    def _states(self, task_id):
        return [event['state'] for event in self._stored(task_id)]

    @contextlib.contextmanager
    def _seen_as(self, task_id, change):
        """Let ``get`` return ``change(record)`` fields on top of one Task."""
        original = self.store.get

        def get(other):
            record = original(other)
            if other == task_id:
                record.update(change(record))
            return record

        with patch.object(self.store, 'get', side_effect=get):
            yield

    def _read_with_raw(self, extra):
        """Read the inbox while the record scan sees ``extra`` fields per Task ID."""
        store = TaskStore(self.store.root)
        original = store._read_at

        def read_at(directory, task_id, **options):
            record = original(directory, task_id, **options)
            if options.get('validate') is False and task_id in extra:
                record = dict(record, **extra[task_id])
            return record

        with patch.object(store, '_read_at', side_effect=read_at):
            return active_pm_inbox.read_inbox(store, self.key)


class DeveloperEventTests(_TerminalCase):
    def test_each_terminal_state_creates_one_event(self):
        for state in TERMINAL:
            with self.subTest(state=state):
                task_id, developer = self._ended_task(state)
                inbox = self._read()
                (event,) = [item for item in inbox['events'] if item['task_id'] == task_id]
                self.assertEqual(
                    (event['source'], event['source_sha'], event['state'], event['run_id']),
                    ('DIRECT_D6_DEVELOPER', SOURCE, 'PENDING',
                     self.store.get(task_id)['run_id']))
                self.assertTrue(event['session_id'].startswith('developer-ended:'))
                self.assertIs(event['current'], False)
                self.assertIsNone(event['active_pm_handoff'])
                self.assertEqual(inbox['blocked'], [])
                # A restarted PM reads the same event and records no second one.
                again = active_pm_inbox.read_inbox(TaskStore(self.store.root), self.key)
                self.assertEqual(
                    [item['event_id'] for item in again['events'] if item['task_id'] == task_id],
                    [event['event_id']])
                self.assertEqual(len(self._stored(task_id)), 1)

    def test_a_run_that_has_not_ended_creates_nothing(self):
        task_id, developer = self._pending_task('codex')
        self.assertEqual(self._read()['events'], [])
        self._dispatch(task_id, developer)
        self.assertEqual(self._read()['events'], [])
        self.assertEqual(self._stored(task_id), [])

    def test_peek_records_nothing(self):
        task_id, _developer = self._ended_task()
        self.assertEqual(active_pm_inbox.peek_inbox(self.store, self.key)['events'], [])
        self.assertEqual(self._stored(task_id), [])

    def test_a_run_with_a_direct_result_creates_no_terminal_event(self):
        task_id, _developer = self._ended_task()
        with patch.object(task_submission_cli, '_active_pm_handoff',
                          return_value={'packet': {'synthetic': True}}), \
             patch.object(active_pm_inbox, '_handoff_already_recorded',
                          return_value=(None, True)):
            self.assertEqual(self._read()['events'], [])
        self.assertEqual(self._stored(task_id), [])

    def test_a_run_that_ends_wakes_the_wait(self):
        task_id, developer = self._pending_task('codex')
        running = self._dispatch(task_id, developer)
        self._read()  # reminds the routes that are idle now
        now = [0.0]
        steps = [lambda: self._end(task_id, running)]

        def sleep(_seconds):
            now[0] += 2.0
            if steps:
                steps.pop()()

        result = active_pm_inbox.wait_inbox(
            self.store, self.key, wait=True, timeout=12, poll=2.0,
            clock=lambda: now[0], sleep=sleep)
        self.assertIs(result['timed_out'], False)
        self.assertEqual([item['task_id'] for item in result['events']], [task_id])

    def test_only_the_reading_pm_session_is_touched(self):
        task_id, _developer = self._ended_task(session=self.other_session)
        before = self.store.get(task_id)
        self.assertEqual(self._read()['events'], [])
        self.assertEqual(self.store.get(task_id), before)
        other = active_pm_inbox.read_inbox(self.store, 'pm-' + self.other_session)
        self.assertEqual([item['task_id'] for item in other['events']], [task_id])

    def test_identity_ignores_timestamps_and_follows_the_error_code(self):
        task_id, _developer = self._ended_task()
        (first,) = self._read()['events']
        with self._seen_as(task_id, lambda record: {
                'updated_at': STAMP,
                'developer': dict(record['developer'], created_at=STAMP)}):
            self.assertEqual([item['event_id'] for item in self._read()['events']],
                             [first['event_id']])
        self._write_developer(task_id, dict(self.store.get(task_id)['developer'],
                                            error_code='CODEX_SYNTHETIC_OTHER'))
        events = self._read()['events']
        # The same run, so the first event stays pending beside the new one.
        self.assertEqual(len({item['event_id'] for item in events}), 2)
        self.assertEqual(len({item['session_id'] for item in events}), 1)

    def test_an_event_the_pm_acked_is_not_created_again(self):
        task_id, _developer = self._ended_task()
        (event,) = self._read()['events']
        active_pm_inbox.ack(self.store, event['event_id'], self.key)
        before = self.store.get(task_id)
        self.assertEqual(self._read()['events'], [])
        self.assertEqual(self.store.get(task_id), before)

    def test_an_invalid_source_commit_is_blocked_and_creates_no_event(self):
        task_id, _developer = self._ended_task()
        with self._seen_as(task_id, lambda record: {
                'developer': dict(record['developer'], source_sha='not-a-commit')}):
            inbox = self._read()
        self.assertEqual(inbox['status'], 'ATTENTION')
        self.assertEqual(inbox['blocked'], [{
            'task_id': task_id, 'code': 'TERMINAL_EVENT_SOURCE_INVALID',
            'unacknowledged_event_count': 0, 'action': 'INSPECT_TASK_RECORD'}])
        self.assertEqual(self._stored(task_id), [])

    def test_a_refused_event_write_is_blocked_with_its_code(self):
        task_id, _developer = self._ended_task()
        error = LLMToolError('synthetic limit')
        error.task_store_error_code = 'COMPLETION_EVENT_LIMIT'
        with patch.object(self.store, 'record_completion_event', side_effect=error):
            inbox = self._read()
        self.assertEqual([(item['task_id'], item['code']) for item in inbox['blocked']],
                         [(task_id, 'COMPLETION_EVENT_LIMIT')])


class DeveloperAckTests(_TerminalCase):
    def _event(self, **options):
        task_id, developer = self._ended_task(**options)
        (event,) = self._read()['events']
        return task_id, developer, event

    def assertAcked(self, task_id, inbox):
        self.assertEqual(inbox['events'], [])
        self.assertEqual(inbox['blocked'], [])
        self.assertEqual(self._states(task_id), ['ACKED'])

    def assertPending(self, task_id, inbox, event):
        self.assertIn(event['event_id'], [item['event_id'] for item in inbox['events']])
        self.assertEqual(self._states(task_id)[0], 'PENDING')

    def test_a_new_run_acks_the_event_and_its_end_creates_another(self):
        task_id, _developer, first = self._event()
        retry = self._developer('codex')
        self._write_developer(task_id, retry)
        self.assertAcked(task_id, self._read())
        acked = self._stored(task_id)
        self.assertAcked(task_id, self._read())
        self.assertEqual(self._stored(task_id), acked)
        self._end(task_id, self._dispatch(task_id, retry))
        (second,) = self._read()['events']
        self.assertNotEqual(second['event_id'], first['event_id'])
        self.assertNotEqual(second['session_id'], first['session_id'])

    def test_a_direct_reassignment_acks_the_event(self):
        task_id, developer, _event = self._event()
        successor = dict(
            self._developer('agy'),
            direct_handoffs=[{'old_assignment': developer['assignment_id'],
                              'old_profile': 'codex'}])
        with self._seen_as(task_id, lambda record: {'developer': successor}):
            inbox = self._read()
        self.assertAcked(task_id, inbox)

    def test_a_retry_dispatch_under_the_same_assignment_acks_the_event(self):
        task_id, developer, _event = self._event()
        entry = {'worker_key': 'codex-developer', 'action': 'ROLE_TIMEOUT_RETRY',
                 'decision': 'ALLOWED', 'assignment_id': developer['assignment_id']}
        running = dict(developer, state='DEVELOPER_DISPATCHING', error_code=None)
        with self._seen_as(task_id, lambda record: {
                'developer': running,
                'dispatch_audit': record.get('dispatch_audit', []) + [entry]}):
            inbox = self._read()
        self.assertAcked(task_id, inbox)

    def test_an_audit_entry_that_starts_no_developer_run_keeps_the_event(self):
        task_id, developer, event = self._event()
        base = {'worker_key': 'codex-developer', 'action': 'DISPATCH', 'decision': 'ALLOWED'}
        for label, change in (
                ('reviewer', {'worker_key': 'codex-reviewer'}),
                ('refused', {'decision': 'BLOCKED'}),
                ('not a run', {'action': 'RECOVERY'}),
                ('other assignment', {'assignment_id': uuid.uuid4().hex})):
            with self.subTest(label=label):
                entry = dict(base, **change)
                with self._seen_as(task_id, lambda record: {
                        'dispatch_audit': record.get('dispatch_audit', []) + [entry]}):
                    inbox = self._read()
                self.assertEqual([item['event_id'] for item in inbox['events']],
                                 [event['event_id']])
                self.assertEqual(self._states(task_id), ['PENDING'])

    def test_a_doubtful_developer_record_keeps_the_event(self):
        task_id, developer, event = self._event()
        without_assignment = {key: value for key, value in developer.items()
                              if key != 'assignment_id'}
        for label, changed in (
                ('no developer', None),
                ('no assignment', dict(without_assignment, state='DEVELOPER_RESPONDED')),
                ('same run in another state', dict(developer, state='DEVELOPER_RESPONDED'))):
            with self.subTest(label=label):
                with self._seen_as(task_id, lambda record: {'developer': changed}):
                    self.assertPending(task_id, self._read(), event)

    def test_abandonment_leaves_no_event_and_creates_none(self):
        task_id, _developer, _event = self._event()
        self.store.abandon(task_id, pm_session_id=self.key, reason='Synthetic abandonment')
        self.assertAcked(task_id, self._read())
        unread, _developer = self._ended_task()
        self.store.abandon(unread, pm_session_id=self.key, reason='Synthetic abandonment')
        self.assertEqual(self._read()['events'], [])
        self.assertEqual(self._stored(unread), [])

    def test_an_event_recorded_around_an_abandonment_is_acked(self):
        task_id, _developer, _event = self._event()
        abandonment = {'reason': 'Synthetic', 'abandoned_at': STAMP,
                       'pm_session_id': self.key}
        with self._seen_as(task_id, lambda record: {'abandonment': abandonment}):
            self.assertAcked(task_id, self._read())

    def test_only_the_closed_lineage_state_acks_the_event(self):
        task_id, _developer, event = self._event()
        for state in ('OPEN', 'PARKED', 'DROPPED', 'STOPPED', 'FAILED_FINAL'):
            with self.subTest(state=state):
                with self._seen_as(task_id, lambda record: {'lineage': {'state': state}}):
                    self.assertPending(task_id, self._read(), event)
        with self._seen_as(task_id, lambda record: {'lineage': {'state': 'CLOSED'}}):
            self.assertAcked(task_id, self._read())

    def test_a_closed_task_gets_no_event(self):
        task_id, _developer = self._ended_task()
        with self._seen_as(task_id, lambda record: {'lineage': {'state': 'CLOSED'}}):
            self.assertEqual(self._read()['events'], [])
        self.assertEqual(self._stored(task_id), [])

    def test_one_continuing_successor_acks_the_event(self):
        task_id, _developer, event = self._event()
        first, second = self._record_pm(), self._record_pm(self.other_session)
        link = {'continues': task_id}
        for label, extra in (
                ('abandoned successor', {first: dict(link, abandonment={'reason': 'x'})}),
                ('two successors', {first: link, second: link}),
                ('another predecessor', {first: {'continues': uuid.uuid4().hex}})):
            with self.subTest(label=label):
                self.assertPending(task_id, self._read_with_raw(extra), event)
        self.assertAcked(task_id, self._read_with_raw({second: link}))

    def test_an_answered_run_gets_no_event(self):
        task_id, _developer = self._ended_task()
        successor = self._record_pm()
        inbox = self._read_with_raw({successor: {'continues': task_id}})
        self.assertEqual(inbox['events'], [])
        self.assertEqual(self._stored(task_id), [])

    def _claim(self, attempt, repair_task_id, **changes):
        claim = {'executor_task': 'synthetic-d6', 'pr': 7, 'head_sha': HEAD,
                 'family': 'pr-7', 'attempt': attempt, 'state': 'DISPATCHED',
                 'repair_task_id': repair_task_id}
        claim.update(changes)
        return claim

    def test_a_later_retry_claim_for_the_repair_run_acks_the_event(self):
        task_id, _developer, event = self._event()
        root, other_root = (self._record_pm(self.other_session),
                            self._record_pm(self.other_session))
        original = self._claim(1, task_id)
        retry = self._claim(2, uuid.uuid4().hex)
        doubts = [('no later claim', [original]),
                  ('earlier claim only', [retry, original])]
        doubts += [(label, [original, dict(retry, **change)]) for label, change in (
            ('failed retry', {'state': 'FAILED'}),
            ('another head', {'head_sha': 'd' * 40}),
            ('another family', {'family': 'pr-7-ec2'}),
            ('another pull request', {'pr': 8}),
            ('another executor', {'executor_task': 'synthetic-other'}),
            ('not a later attempt', {'attempt': 1}))]
        for label, claims in doubts:
            with self.subTest(label=label):
                inbox = self._read_with_raw({root: {'review_repair_claims': claims}})
                self.assertPending(task_id, inbox, event)
        claims = {'review_repair_claims': [original, retry]}
        with self.subTest(label='two records name the repair Task'):
            inbox = self._read_with_raw({root: claims, other_root: claims})
            self.assertPending(task_id, inbox, event)
        self.assertAcked(task_id, self._read_with_raw({root: claims}))

    def test_a_failed_acknowledgement_stays_pending_until_a_later_read(self):
        task_id, _developer, event = self._event()
        self._write_developer(task_id, self._developer('codex'))
        with patch.object(self.store, 'ack_completion_event',
                          side_effect=LLMToolError('synthetic ack failure')):
            inbox = self._read()
        self.assertEqual([item['event_id'] for item in inbox['events']], [event['event_id']])
        self.assertAcked(task_id, self._read())


class ReviewEventTests(_TerminalCase):
    def _claims(self, task_id):
        return self.store.get(task_id).get('review_dispatch_claim', [])

    def _write_claims(self, task_id, claims):
        with patch.object(worker_dispatch, 'authorize_task_store_change', return_value=None):
            self.store.update(task_id, review_dispatch_claim=claims)

    def _add_claim(self, task_id, version=1, head=HEAD):
        claim = {'executor_task': 'synthetic-d6', 'pr': 7, 'head_sha': head,
                 'version': version, 'state': 'CLAIMED',
                 'reviewer_task': 'reviewer-synthetic-%d' % version,
                 'native_session_id': None, 'account_mode': 'CODEX_CLI',
                 'claimed_at': STAMP, 'updated_at': STAMP, 'review_kind': 'formal'}
        self._write_claims(task_id, self._claims(task_id) + [claim])

    def _make_unknown(self, task_id):
        claims = self._claims(task_id)
        claims[-1] = dict(claims[-1], state='UNKNOWN',
                          native_session_id='synthetic-native-session',
                          unknown_reason='CAUSE_NOT_ESTABLISHED')
        self._write_claims(task_id, claims)

    def _unknown_event(self):
        task_id = self._record_pm()
        self._add_claim(task_id)
        self._make_unknown(task_id)
        (event,) = self._read()['events']
        return task_id, event

    def _settled(self, task_id):
        claims = self._claims(task_id)
        claims[0] = {key: value for key, value in claims[0].items()
                     if key != 'unknown_reason'}
        claims[0]['state'] = 'DISPATCHED'
        return claims

    def test_an_unknown_claim_creates_one_event(self):
        task_id = self._record_pm()
        self._add_claim(task_id)
        self.assertEqual(self._read()['events'], [])
        self._make_unknown(task_id)
        (event,) = self._read()['events']
        self.assertEqual((event['task_id'], event['source'], event['source_sha']),
                         (task_id, 'HOST_WORKER', HEAD))
        self.assertTrue(event['session_id'].startswith('review-unknown:'))
        expected = hashlib.sha256(
            b'llmtool-active-pm-review-unknown-event-v1\0' + '\0'.join((
                task_id, '7', '1', HEAD, 'reviewer-synthetic-1')).encode()).hexdigest()[:32]
        self.assertEqual(event['event_id'], expected)
        self.assertEqual([item['event_id'] for item in self._read()['events']], [expected])
        self.assertEqual(len(self._stored(task_id)), 1)

    def test_the_event_is_not_review_evidence_and_a_recovery_acks_it(self):
        task_id, _event = self._unknown_event()
        # The TaskStore still needs a Reviewer event before the claim can settle.
        with self.assertRaises(LLMToolError):
            self._write_claims(task_id, self._settled(task_id))
        reviewer = uuid.uuid4().hex
        self.store.record_completion_event(
            task_id, event_id=reviewer, run_id=self.store.get(task_id)['run_id'],
            session_id='reviewer-synthetic-1', source='REVIEWER', source_sha=HEAD,
            sequence=0, payload_sha256='b' * 64)
        self._write_claims(task_id, self._settled(task_id))
        inbox = self._read()
        self.assertEqual([item['event_id'] for item in inbox['events']], [reviewer])
        self.assertEqual(self._states(task_id), ['ACKED', 'PENDING'])
        self.assertEqual([item['event_id'] for item in self._read()['events']], [reviewer])

    def test_a_higher_formal_version_on_the_same_head_acks_the_event(self):
        task_id, _event = self._unknown_event()
        self._add_claim(task_id, version=2)
        self.assertEqual(self._read()['events'], [])
        self.assertEqual(self._states(task_id), ['ACKED'])

    def test_a_higher_unknown_claim_replaces_the_event(self):
        task_id, first = self._unknown_event()
        self._add_claim(task_id, version=2)
        self._make_unknown(task_id)
        (second,) = self._read()['events']
        self.assertNotEqual(second['event_id'], first['event_id'])
        self.assertEqual(self._states(task_id), ['ACKED', 'PENDING'])

    def test_other_claims_keep_the_event(self):
        task_id, event = self._unknown_event()
        self._add_claim(task_id, version=2, head='d' * 40)
        self.assertEqual([item['event_id'] for item in self._read()['events']],
                         [event['event_id']])
        original = self._claims(task_id)[0]
        higher = dict(original, version=3, state='CLAIMED')
        for label, claims in (
                ('ruling claim', [original, dict(higher, purpose='dispute_ruling')]),
                ('security claim', [original, dict(higher, review_kind='security')]),
                ('other pull request', [original, dict(higher, pr=8)]),
                ('claim gone', []),
                ('unexpected state', [dict(original, state='CLAIMED')])):
            with self.subTest(label=label):
                with self._seen_as(task_id, lambda record: {
                        'review_dispatch_claim': claims}):
                    inbox = self._read()
                self.assertIn(event['event_id'],
                              [item['event_id'] for item in inbox['events']])
                self.assertEqual(self._states(task_id)[0], 'PENDING')

    def test_a_closed_or_abandoned_task_acks_the_event(self):
        task_id, event = self._unknown_event()
        with self._seen_as(task_id, lambda record: {'lineage': {'state': 'CLOSED'}}):
            self.assertEqual(self._read()['events'], [])
        self.assertEqual(self._states(task_id), ['ACKED'])
        abandoned, _event = self._unknown_event()
        self.store.abandon(abandoned, pm_session_id=self.key, reason='Synthetic abandonment')
        self.assertEqual(self._read()['events'], [])
        self.assertEqual(self._states(abandoned), ['ACKED'])

    def test_an_invalid_claim_head_is_blocked_and_creates_no_event(self):
        task_id = self._record_pm()
        self._add_claim(task_id)
        self._make_unknown(task_id)
        with self._seen_as(task_id, lambda record: {'review_dispatch_claim': [
                dict(record['review_dispatch_claim'][0], head_sha='not-a-commit')]}):
            inbox = self._read()
        self.assertEqual([(item['task_id'], item['code']) for item in inbox['blocked']],
                         [(task_id, 'TERMINAL_EVENT_SOURCE_INVALID')])
        self.assertEqual(self._stored(task_id), [])


if __name__ == '__main__':
    unittest.main()
