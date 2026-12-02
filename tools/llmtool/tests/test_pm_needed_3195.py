"""#3195 part A: which Tasks need the PM, derived from TaskStore records alone.

Offline only. The derivation tests use synthetic Task records in memory (and a
fake decision where a step is hard to reach from a record); the inbox tests use
the isolated TaskStore fixture of test_idle_route_reminder with raw synthetic
record files. No provider, GitHub, Git or process list is used, and no
credential-shaped strings appear: every value is a synthetic placeholder.
"""

import json
import os
import unittest
import uuid
from datetime import timedelta
from unittest.mock import patch

from llmtool import active_pm_inbox, idle_route_notes, idle_route_reminder
from llmtool import review_dispatch, task_completion
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore
import test_idle_route_reminder as fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


HEAD = 'a' * 40
OLD_HEAD = 'b' * 40
PR = 7
CODEX = 'codex-developer'
ROUTES = fixture.ROUTES
ROUTE_OF = {profile: route for profile, (route, _s, _p) in fixture.PROFILES.items()}


def _task(profile='codex', state='DEVELOPER_RESPONDED', **extra):
    """(task ID, record) of a synthetic Task with a completion and a published PR."""
    task_id = uuid.uuid4().hex
    record = {
        'task_id': task_id,
        'developer': {'provider_profile': profile, 'state': state},
        'completion': {'state': 'WAITING_PM',
                       'evidence': {'result': {'result_head': HEAD}}},
        'published_pr': {'pr': PR, 'head_sha': HEAD},
    }
    record.update(extra)
    return task_id, record


def _claim(state='COMPLETED', version=1, head=HEAD, **extra):
    return dict({'pr': PR, 'head_sha': head, 'state': state, 'version': version}, **extra)


def _event(outcome, findings=None, version=1):
    event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': version,
             'outcome': outcome}
    if findings is not None:
        event['findings_count'] = findings
    return event


def _failed_review(findings=2, **extra):
    """A Task whose newest review FAILed with ``findings`` findings."""
    return _task(review_dispatch_claim=[_claim()],
                 completion_events=[_event('REVIEW_FAIL', findings)], **extra)


def _repair_claim(state, head=OLD_HEAD, repair_id=None, **extra):
    return dict({'repair_task_id': repair_id or uuid.uuid4().hex, 'state': state,
                 'pr': PR, 'head_sha': head, 'version': 1, 'attempt': 1,
                 'family': 'pr-%d' % PR}, **extra)


def _fake(step):
    return lambda _record, _d6, _pr, _related: step


def _derive(*tasks, extra=None, decide=None):
    records = dict(tasks)
    records.update(extra or {})
    return idle_route_reminder.derive_pm_needed(records, decide=decide)


def _entry(task_id, code, worker=CODEX, **more):
    return dict({'task_id': task_id, 'worker': worker, 'code': code}, **more)


class StopTests(unittest.TestCase):
    def test_each_listed_stop_is_reported_for_the_route_of_its_developer(self):
        stops = (
            ('DEVELOPER_ATTENTION', 'DEVELOPER_ATTENTION'),
            ('DEVELOPER_START_FAILED', 'DEVELOPER_START_FAILED'),
            # An exact-head remote-test receipt of SHA_MISMATCH or NOT_EXECUTED.
            ('NEEDS_ATTENTION', 'NEEDS_ATTENTION'),
            ('REPAIR_OUTCOME_UNKNOWN', 'REPAIR_OUTCOME_UNKNOWN'),
            ('REVIEW_NO_CODE_FINDING', 'REVIEW_NO_CODE_FINDING'),
            ('REVIEWER_ATTENTION', 'REVIEWER_ATTENTION'),
            ('REVIEW_NOT_POSTED', 'REVIEW_RESULT_REFUSED'),
        )
        for step, code in stops:
            with self.subTest(step=step):
                task_id, record = _task()
                self.assertEqual(_derive((task_id, record), decide=_fake(step)),
                                 [_entry(task_id, code)])

    def test_a_stored_review_refusal_is_reported_with_the_reason_it_is_not_decided(self):
        reason = sorted(review_dispatch.REVIEW_FAILURE_REASONS)[0]
        for step in ('REVIEW_UNUSABLE_STOPPED', 'REVIEW_REDISPATCH'):
            with self.subTest(step=step):
                task_id, record = _task(review_dispatch_claim=[
                    _claim('UNKNOWN', failure_reason=reason)])
                found = _derive((task_id, record), decide=_fake(step))
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0]['task_id'], task_id)
                self.assertEqual(found[0]['code'], 'REVIEW_UNUSABLE_STOPPED')
                self.assertTrue(found[0]['reason'].startswith('REVIEW_RERUN_'))

    def test_a_refusal_with_more_than_one_claim_on_the_head_needs_the_pm(self):
        reason = sorted(review_dispatch.REVIEW_FAILURE_REASONS)[0]
        task_id, record = _task(review_dispatch_claim=[
            _claim('UNKNOWN', 1, failure_reason=reason),
            _claim('UNKNOWN', 2, failure_reason=reason)])
        found = _derive((task_id, record), decide=_fake('REVIEW_UNUSABLE_STOPPED'))
        self.assertEqual([item['code'] for item in found], ['REVIEW_CLAIMS_AMBIGUOUS'])

    def test_a_task_waiting_to_record_a_review_result_needs_the_pm(self):
        # Task advance records the result itself but refuses it when the verdict
        # cannot be posted; with records alone that is undecidable, so it is
        # reported, never dropped.
        task_id, record = _task()
        self.assertEqual(
            _derive((task_id, record), decide=_fake('RECORD_REVIEW_RESULT')),
            [_entry(task_id, 'REVIEW_RESULT_REFUSED')])

    def test_the_real_decision_to_record_a_result_is_reported_as_refusable(self):
        # A review claim that finished with no reviewer event recorded: the real
        # decision answers RECORD_REVIEW_RESULT.
        for state in ('DISPATCHED', 'COMPLETED'):
            with self.subTest(state=state):
                task_id, record = _task(review_dispatch_claim=[_claim(state)])
                self.assertEqual(_derive((task_id, record)),
                                 [_entry(task_id, 'REVIEW_RESULT_REFUSED')])

    def test_a_result_recorded_by_a_reviewer_event_is_not_reported_as_refusable(self):
        task_id, record = _task(review_dispatch_claim=[_claim()],
                                completion_events=[_event('REVIEW_PASS')])
        self.assertNotIn('REVIEW_RESULT_REFUSED',
                         [item['code'] for item in _derive((task_id, record))])

    def test_steps_that_task_advance_takes_itself_are_not_reported(self):
        for step in ('PUBLISH', 'WAITING_REPAIR', 'DISPATCH_REVIEW', 'RUN_REMOTE_TEST',
                     'RUN_TASK_COMPLETE', 'READY_FOR_INTEGRATION',
                     'WAITING_OWNER', 'SOME_OTHER_STEP'):
            with self.subTest(step=step):
                self.assertEqual(_derive(_task(), decide=_fake(step)), [])

    def test_the_real_decision_names_developer_and_reviewer_stops(self):
        cases = (
            ('developer attention', _task(state='DEVELOPER_UNAVAILABLE'),
             'DEVELOPER_ATTENTION'),
            ('output rejected', _task(state='DEVELOPER_OUTPUT_REJECTED'),
             'DEVELOPER_ATTENTION'),
            ('outcome unknown', _task(state='DEVELOPER_OUTCOME_UNKNOWN'),
             'DEVELOPER_ATTENTION'),
            ('reviewer attention', _task(review_dispatch_claim=[_claim()],
                                         completion_events=[_event('REVIEW_BLOCKED')]),
             'REVIEWER_ATTENTION'),
            ('fail without a code finding', _failed_review(findings=0),
             'REVIEW_NO_CODE_FINDING'),
        )
        for name, (task_id, record), code in cases:
            with self.subTest(name=name):
                self.assertEqual(_derive((task_id, record)), [_entry(task_id, code)])

    def test_each_developer_profile_is_attributed_to_its_own_route(self):
        for profile, route in ROUTE_OF.items():
            with self.subTest(profile=profile):
                task_id, record = _task(profile, 'DEVELOPER_UNAVAILABLE')
                self.assertEqual(_derive((task_id, record)),
                                 [_entry(task_id, 'DEVELOPER_ATTENTION', route)])

    def test_a_task_without_a_nameable_route_is_reported_without_one(self):
        task_id, record = _task(state='DEVELOPER_UNAVAILABLE')
        record['developer'] = None
        self.assertEqual(_derive((task_id, record)),
                         [_entry(task_id, 'DEVELOPER_ATTENTION', None)])

    def test_routes_are_reported_per_task_sorted_by_task_id(self):
        first = _task('agy', 'DEVELOPER_UNAVAILABLE')
        second = _task('codex', 'DEVELOPER_UNAVAILABLE')
        found = _derive(first, second)
        self.assertEqual([item['task_id'] for item in found],
                         sorted([first[0], second[0]]))
        self.assertEqual({item['task_id']: item['worker'] for item in found},
                         {first[0]: 'agy', second[0]: CODEX})


class RepairTests(unittest.TestCase):
    def test_the_first_review_repair_is_left_to_task_advance(self):
        task_id, record = _failed_review()
        self.assertEqual(_derive((task_id, record)), [])

    def test_a_review_repair_after_an_earlier_one_needs_the_pm(self):
        # The earlier repair's child Task is readable, so only the repair count
        # is in question, not the chain.
        child = uuid.uuid4().hex
        task_id, record = _failed_review(
            review_repair_claims=[_repair_claim('FAILED', repair_id=child)])
        readable = {'task_id': child, 'state': 'PM_PENDING', 'developer': None}
        self.assertEqual(_derive((task_id, record), extra={child: readable}),
                         [_entry(task_id, 'REVIEW_REPAIR_PM_REQUIRED')])

    def test_a_repair_step_of_a_head_with_no_review_claim_is_a_test_repair(self):
        child = uuid.uuid4().hex
        task_id, record = _task(review_repair_claims=[
            _repair_claim('FAILED', repair_id=child)])
        readable = {'task_id': child, 'state': 'PM_PENDING', 'developer': None}
        self.assertEqual(_derive((task_id, record), extra={child: readable},
                                 decide=_fake('REPAIR_REVIEW')), [])

    def test_a_repair_retry_on_a_reviewed_head_needs_the_pm(self):
        child = uuid.uuid4().hex
        task_id, record = _failed_review(
            review_repair_claims=[_repair_claim('DISPATCHED', HEAD, repair_id=child)])
        pending = {'task_id': child, 'state': 'PM_PENDING', 'developer': None}
        self.assertEqual(
            _derive((task_id, record), extra={child: pending},
                    decide=_fake('REPAIR_RETRY')),
            [_entry(task_id, 'REVIEW_REPAIR_PM_REQUIRED')])

    def test_a_live_repair_is_not_reported(self):
        child = uuid.uuid4().hex
        task_id, record = _failed_review(
            review_repair_claims=[_repair_claim('DISPATCHED', HEAD, repair_id=child)])
        # A repair Task that is claimed and not yet running: the real decision
        # waits for it, so the parent Task needs nothing from the PM.
        pending = {'task_id': child, 'state': 'PM_PENDING', 'developer': None}
        self.assertEqual(_derive((task_id, record), extra={child: pending}), [])
        self.assertEqual(_derive((task_id, record), extra={child: pending},
                                 decide=_fake('WAITING_REPAIR')), [])

    def test_a_repair_whose_outcome_is_unknown_needs_the_pm(self):
        child = uuid.uuid4().hex
        task_id, record = _failed_review(
            review_repair_claims=[_repair_claim('DISPATCHED', HEAD, repair_id=child)])
        child_record = {'task_id': child}
        with patch('llmtool.task_advance.derive_repair_state', return_value='UNKNOWN'):
            self.assertEqual(
                _derive((task_id, record), extra={child: child_record}),
                [_entry(task_id, 'REPAIR_OUTCOME_UNKNOWN')])

    def test_an_unreadable_repair_child_of_a_live_claim_needs_the_pm(self):
        child = uuid.uuid4().hex
        # An unreadable child record is itself a record that cannot be read, so
        # it is reported on its own beside the parent that waits for it.
        for name, extra, own in (
                ('missing', {}, []),
                ('unreadable', {child: None},
                 [_entry(child, 'PM_NEEDED_RECORD_UNREADABLE', None)])):
            with self.subTest(name=name):
                task_id, record = _failed_review(
                    review_repair_claims=[_repair_claim('DISPATCHED', HEAD, repair_id=child)])
                expected = sorted(
                    [_entry(task_id, 'REPAIR_TASK_RECORD_UNAVAILABLE')] + own,
                    key=lambda item: item['task_id'])
                self.assertEqual(_derive((task_id, record), extra=extra), expected)

    def test_an_unreadable_repair_child_needs_the_pm_whatever_the_claim_state(self):
        for state in ('CLAIMED', 'DISPATCHED', 'UNKNOWN', 'FAILED', 'COMPLETED',
                      'SOME_OTHER_STATE'):
            for name, extra in (('missing', {}), ('unreadable', 'unreadable')):
                with self.subTest(state=state, child=name):
                    child = uuid.uuid4().hex
                    task_id, record = _failed_review(review_repair_claims=[
                        _repair_claim(state, HEAD, repair_id=child)])
                    own = []
                    if extra == 'unreadable':
                        extra = {child: None}
                        own = [_entry(child, 'PM_NEEDED_RECORD_UNREADABLE', None)]
                    expected = sorted(
                        [_entry(task_id, 'REPAIR_TASK_RECORD_UNAVAILABLE')] + own,
                        key=lambda item: item['task_id'])
                    self.assertEqual(_derive((task_id, record), extra=extra), expected)

    def test_a_failed_test_repair_claim_with_an_unreadable_child_needs_the_pm(self):
        # A test-failure repair: the head has no review claim, and the claim
        # FAILED. Its child record is gone, so the chain is in doubt.
        child = uuid.uuid4().hex
        task_id, record = _task(review_repair_claims=[
            _repair_claim('FAILED', HEAD, repair_id=child)])
        self.assertEqual(_derive((task_id, record)),
                         [_entry(task_id, 'REPAIR_TASK_RECORD_UNAVAILABLE')])
        self.assertEqual(_derive((task_id, record), decide=_fake('REPAIR_RETRY')),
                         [_entry(task_id, 'REPAIR_TASK_RECORD_UNAVAILABLE')])

    def test_a_repair_claim_that_names_no_child_needs_the_pm(self):
        task_id, record = _task(review_repair_claims=[
            _repair_claim('FAILED', HEAD, repair_id=None, repair_task_id=None)])
        self.assertEqual(_derive((task_id, record)),
                         [_entry(task_id, 'REPAIR_TASK_RECORD_UNAVAILABLE')])

    def test_a_chain_in_doubt_counts_as_a_repair_already_used(self):
        task_id, record = _failed_review(continues='f' * 32)
        self.assertEqual(_derive((task_id, record)),
                         [_entry(task_id, 'REVIEW_REPAIR_PM_REQUIRED')])

    def test_a_task_continued_by_two_records_is_in_doubt(self):
        task_id, record = _failed_review()
        forks = [(uuid.uuid4().hex, {'task_id': None, 'continues': task_id})
                 for _ in range(2)]
        for fork_id, fork in forks:
            fork['task_id'] = fork_id
        self.assertEqual(_derive((task_id, record), *forks),
                         [_entry(task_id, 'REVIEW_REPAIR_PM_REQUIRED')])


class UndecidableTests(unittest.TestCase):
    def test_more_than_one_live_claim_on_one_head_needs_the_pm(self):
        for states in (('DISPATCHED', 'DISPATCHED'), ('CLAIMED', 'DISPATCHED')):
            with self.subTest(states=states):
                task_id, record = _task(review_dispatch_claim=[
                    _claim(states[0], 1), _claim(states[1], 2)])
                self.assertEqual(_derive((task_id, record)),
                                 [_entry(task_id, 'REVIEW_CLAIMS_AMBIGUOUS')])

    def test_more_than_one_finished_claim_on_one_head_needs_the_pm(self):
        # No review event matches, so the decision alone would record a result
        # and leave the Task out; two claims on one head are in doubt either way.
        for states in (('COMPLETED', 'COMPLETED'), ('COMPLETED', 'DISPATCHED'),
                       ('COMPLETED', 'UNKNOWN')):
            with self.subTest(states=states):
                task_id, record = _task(review_dispatch_claim=[
                    _claim(states[0], 1), _claim(states[1], 2)])
                self.assertEqual(_derive((task_id, record)),
                                 [_entry(task_id, 'REVIEW_CLAIMS_AMBIGUOUS')])

    def test_a_refused_claim_followed_by_another_claim_on_one_head_needs_the_pm(self):
        reason = sorted(review_dispatch.REVIEW_FAILURE_REASONS)[0]
        for state in ('COMPLETED', 'DISPATCHED', 'CLAIMED'):
            with self.subTest(state=state):
                task_id, record = _task(review_dispatch_claim=[
                    _claim('UNKNOWN', 1, failure_reason=reason), _claim(state, 2)])
                self.assertEqual(_derive((task_id, record)),
                                 [_entry(task_id, 'REVIEW_CLAIMS_AMBIGUOUS')])

    def test_one_claim_on_the_head_is_not_ambiguous(self):
        # A claim on an older head does not count against the current head.
        task_id, record = _task(review_dispatch_claim=[
            _claim('COMPLETED', 1, head=OLD_HEAD),
            _claim('COMPLETED', 2, head=HEAD)],
            completion_events=[_event('REVIEW_PASS', version=2)])
        self.assertNotIn('REVIEW_CLAIMS_AMBIGUOUS',
                         [item['code'] for item in _derive((task_id, record))])
        reason = sorted(review_dispatch.REVIEW_FAILURE_REASONS)[0]
        task_id, record = _task(review_dispatch_claim=[
            _claim('UNKNOWN', 1, failure_reason=reason)])
        self.assertNotIn('REVIEW_CLAIMS_AMBIGUOUS',
                         [item['code'] for item in _derive((task_id, record))])

    def test_an_unreadable_record_needs_the_pm_and_has_no_route(self):
        unreadable = uuid.uuid4().hex
        garbled = uuid.uuid4().hex
        found = _derive(extra={unreadable: None, garbled: 'not-a-record'})
        self.assertEqual(
            sorted(found, key=lambda item: item['task_id']),
            sorted([_entry(unreadable, 'PM_NEEDED_RECORD_UNREADABLE', None),
                    _entry(garbled, 'PM_NEEDED_RECORD_UNREADABLE', None)],
                   key=lambda item: item['task_id']))

    def test_a_decision_that_fails_needs_the_pm(self):
        def broken(*_args):
            raise RuntimeError('synthetic failure')

        task_id, record = _task()
        self.assertEqual(_derive((task_id, record), decide=broken),
                         [_entry(task_id, 'PM_NEEDED_UNDECIDABLE')])

    def test_malformed_repair_claims_need_the_pm(self):
        for claims in ('not-a-list', ['not-a-claim']):
            with self.subTest(claims=claims):
                task_id, record = _task(review_repair_claims=claims)
                self.assertEqual(_derive((task_id, record)),
                                 [_entry(task_id, 'PM_NEEDED_UNDECIDABLE')])

    def test_a_repair_step_without_a_recorded_head_or_pr_needs_the_pm(self):
        task_id, record = _task()
        del record['published_pr']
        self.assertEqual(_derive((task_id, record), decide=_fake('REPAIR_REVIEW')),
                         [_entry(task_id, 'PM_NEEDED_UNDECIDABLE')])

    def test_no_decision_uses_github_git_or_a_provider(self):
        outside = []

        def forbidden(*args, **_kwargs):
            outside.append(args)
            raise OSError('a derivation never reads outside the records')

        reason = sorted(review_dispatch.REVIEW_FAILURE_REASONS)[0]
        refused = _task(review_dispatch_claim=[_claim('UNKNOWN', failure_reason=reason)])
        with patch.object(task_completion, '_github_get', side_effect=forbidden), \
                patch('subprocess.run', side_effect=forbidden), \
                patch('subprocess.Popen', side_effect=forbidden):
            _derive(_failed_review(), _failed_review(findings=0),
                    _task(state='DEVELOPER_UNAVAILABLE'))
            _derive(refused, decide=_fake('REVIEW_REDISPATCH'))
            _derive(refused, decide=_fake('REVIEW_UNUSABLE_STOPPED'))
        self.assertEqual(outside, [])


class NotJudgedTests(unittest.TestCase):
    def test_a_task_that_needs_nothing_more_is_not_reported(self):
        cases = {
            'abandoned': {'abandonment': {'reason': 'synthetic'}},
            'closed lineage': {'lineage': {'state': 'CLOSED'}},
            'merged attempt': {'merge_attempt': {'state': 'MERGED'}},
            'merge event': {'completion_events': [{
                'source': 'GITHUB', 'marker_type': 'merge', 'marker_status': 'MERGED'}]},
        }
        for name, extra in cases.items():
            with self.subTest(name=name):
                self.assertEqual(
                    _derive(_task(state='DEVELOPER_UNAVAILABLE', **extra)), [])

    def test_a_running_developer_is_left_to_the_stale_run_check(self):
        for state in ('DEVELOPER_PENDING', 'DEVELOPER_DISPATCHING'):
            with self.subTest(state=state):
                self.assertEqual(_derive(_task(state=state)), [])

    def test_a_task_without_a_completion_record_is_not_judged(self):
        task_id, record = _task(state='DEVELOPER_UNAVAILABLE')
        del record['completion']
        self.assertEqual(_derive((task_id, record)), [])

    def test_a_task_not_yet_published_is_left_to_task_advance(self):
        task_id, record = _task()
        del record['published_pr']
        self.assertEqual(_derive((task_id, record)), [])

    def test_group_pm_needed_lists_routes_in_order_with_no_route_last(self):
        grouped = idle_route_reminder.group_pm_needed([
            _entry('t1', 'DEVELOPER_ATTENTION', None),
            _entry('t2', 'REVIEWER_ATTENTION', 'codex-developer'),
            _entry('t3', 'REVIEW_UNUSABLE_STOPPED', 'agy', reason='REVIEW_RERUN_UNDECIDABLE'),
            _entry('t4', 'DEVELOPER_ATTENTION', 'agy')])
        self.assertEqual(grouped, [
            {'worker': 'agy', 'tasks': [
                {'task_id': 't3', 'code': 'REVIEW_UNUSABLE_STOPPED',
                 'reason': 'REVIEW_RERUN_UNDECIDABLE'},
                {'task_id': 't4', 'code': 'DEVELOPER_ATTENTION'}]},
            {'worker': 'codex-developer', 'tasks': [
                {'task_id': 't2', 'code': 'REVIEWER_ATTENTION'}]},
            {'worker': None, 'tasks': [
                {'task_id': 't1', 'code': 'DEVELOPER_ATTENTION'}]}])


class _PmCase(fixture._Case):
    """A real isolated TaskStore holding raw synthetic record files."""

    def setUp(self):
        super().setUp()
        self.clock = [fixture._now()]
        for patcher in (
                patch.object(idle_route_notes, '_now', side_effect=lambda: self.clock[0]),
                # The validated session scan rejects raw records; the derivation
                # reads them unvalidated, like the route view does.
                patch.object(active_pm_inbox, '_session_records', return_value=([], 0))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _write_raw(self, record):
        path = self.store.root / (record['task_id'] + '.json')
        path.write_text(json.dumps(record), encoding='utf-8')
        os.chmod(path, 0o600)
        return path

    def _raw_task(self, profile='codex', state='DEVELOPER_UNAVAILABLE', completion=True):
        task_id = uuid.uuid4().hex
        record = {'task_id': task_id,
                  'developer': {'provider_profile': profile, 'state': state,
                                'assignment_id': uuid.uuid4().hex,
                                'created_at': fixture._stamp(fixture._now())}}
        if completion:
            record['completion'] = {'state': 'WAITING_PM'}
        self._write_raw(record)
        return task_id

    def _only_codex(self):
        self.policy = {route: 'OWNER_PAUSED' for route in ROUTES if route != CODEX}

    def _note(self):
        return idle_route_notes.record(self.store, route=CODEX, kind='NO_ELIGIBLE_WORK',
                                       reason='Synthetic reason.')

    def _wait(self, *steps, timeout=12, wake_on_new=False):
        now = [0.0]
        pending = list(steps)
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += 2.0
            if pending:
                pending.pop(0)()

        result = active_pm_inbox.wait_inbox(
            self.store, self.key, wait=True, timeout=timeout, poll=2.0,
            clock=lambda: now[0], sleep=sleep, wake_on_new=wake_on_new)
        return result, len(sleeps)


class InboxViewTests(_PmCase):
    def test_the_inbox_shows_per_route_the_tasks_that_need_the_pm(self):
        codex = self._raw_task('codex')
        agy = self._raw_task('agy')
        self._raw_task('claude', completion=False)
        inbox = self._read()
        self.assertEqual(inbox['pm_needed'], [
            {'worker': 'agy', 'tasks': [{'task_id': agy, 'code': 'DEVELOPER_ATTENTION'}]},
            {'worker': CODEX, 'tasks': [{'task_id': codex, 'code': 'DEVELOPER_ATTENTION'}]}])
        self.assertEqual(inbox['status'], 'OK')

    def test_the_key_is_absent_when_no_task_needs_the_pm(self):
        self._raw_task('codex', completion=False)
        inbox = self._read()
        self.assertEqual(set(inbox), fixture.INBOX_KEYS)

    def test_a_task_without_a_route_makes_the_status_attention(self):
        task_id = uuid.uuid4().hex
        self._write_raw({'task_id': task_id, 'developer': None,
                         'completion': {'state': 'WAITING_PM'}})
        inbox = self._read()
        self.assertEqual(inbox['pm_needed'], [
            {'worker': None, 'tasks': [{'task_id': task_id, 'code': 'DEVELOPER_ATTENTION'}]}])
        self.assertEqual(inbox['status'], 'ATTENTION')

    def test_a_peek_does_not_report_them(self):
        self._raw_task()
        self.assertNotIn('pm_needed', active_pm_inbox.peek_inbox(self.store, self.key))

    def test_an_unreadable_task_is_listed_beside_the_readable_ones(self):
        readable = self._raw_task()
        unreadable = self._raw_record('not-an-object').stem
        inbox = self._read()
        # The route view stays closed, and the unreadable Task is not omitted.
        self.assertEqual(inbox['developer_routes']['error_code'], fixture.STORE_CODE)
        self.assertEqual(inbox['status'], 'ATTENTION')
        self.assertEqual(inbox['pm_needed'], [
            {'worker': CODEX, 'tasks': [
                {'task_id': readable, 'code': 'DEVELOPER_ATTENTION'}]},
            {'worker': None, 'tasks': [
                {'task_id': unreadable, 'code': 'PM_NEEDED_RECORD_UNREADABLE'}]}])
        self.assertEqual(
            sorted(item['task_id'] for item in
                   idle_route_reminder.observe_pm_needed(self.store, rescan=True)),
            sorted([readable, unreadable]))

    def test_a_record_with_a_bad_mode_is_listed_and_the_rest_still_judged(self):
        readable = self._raw_task('agy')
        path = self._write_raw({'task_id': uuid.uuid4().hex, 'developer': None})
        os.chmod(path, 0o644)
        found = idle_route_reminder.observe_pm_needed(self.store, rescan=True)
        self.assertEqual(
            sorted((item['task_id'], item['code']) for item in found),
            sorted([(readable, 'DEVELOPER_ATTENTION'),
                    (path.stem, 'PM_NEEDED_RECORD_UNREADABLE')]))

    def test_a_record_the_inbox_scan_found_unreadable_is_not_judged_clean(self):
        # The inbox's validated scan counts a record that parses but fails
        # validation; the derivation then validates each record too.
        readable = self._raw_task()
        invalid = self._write_raw({'task_id': uuid.uuid4().hex, 'synthetic': 'invalid'})
        original = self.store._read_at

        def validating(directory, task_id, **options):
            # The synthetic raw records are minimal, so real full validation
            # would refuse every one of them. It is modelled here instead:
            # every read parses without validation, and only the record built
            # to be invalid is refused when validation is asked for.
            validate = options.get('validate', True)
            record = original(directory, task_id, **{**options, 'validate': False})
            if validate and task_id == invalid.stem:
                raise LLMToolError('synthetic validation failure')
            return record

        with patch.object(self.store, '_read_at', side_effect=validating):
            found = idle_route_reminder.observe_pm_needed(
                self.store, unreadable_records=True, rescan=True)
        self.assertEqual(
            sorted((item['task_id'], item['code']) for item in found),
            sorted([(readable, 'DEVELOPER_ATTENTION'),
                    (invalid.stem, 'PM_NEEDED_RECORD_UNREADABLE')]))

    def test_a_store_whose_ids_cannot_be_read_is_unknown_not_empty(self):
        self._raw_task()
        with patch.object(self.store, 'task_ids', side_effect=OSError('synthetic')):
            self.assertIsNone(
                idle_route_reminder.observe_pm_needed(self.store, rescan=True))

    def test_more_than_one_finished_claim_on_a_stored_task_is_listed(self):
        task_id, record = _task(review_dispatch_claim=[
            _claim('COMPLETED', 1), _claim('COMPLETED', 2)])
        self._write_raw(record)
        inbox = self._read()
        self.assertEqual(inbox['pm_needed'], [
            {'worker': CODEX, 'tasks': [
                {'task_id': task_id, 'code': 'REVIEW_CLAIMS_AMBIGUOUS'}]}])

    def test_the_route_view_is_unchanged(self):
        self._raw_task()
        view = idle_route_reminder.observe(self.store)
        self.assertEqual(view, {'idle': ROUTES, 'excused': [], 'unknown': []})

    def test_the_derivation_writes_nothing_and_reads_each_record_once(self):
        self._raw_task()
        self._raw_task(completion=False)
        before = {path.name: path.read_bytes() for path in self.store.root.iterdir()}
        forbidden = AssertionError('the derivation never writes')
        calls = []
        original = self.store._read_at

        def counting(directory, task_id, **options):
            calls.append(task_id)
            return original(directory, task_id, **options)

        with patch.object(TaskStore, '_write', side_effect=forbidden), \
                patch.object(TaskStore, '_write_sidecar_at', side_effect=forbidden), \
                patch.object(self.store, '_read_at', side_effect=counting):
            first = idle_route_reminder.observe_pm_needed(self.store, rescan=True)
            self.assertEqual(len(first), 1)
            self.assertEqual(len(calls), 2)
            self.assertEqual(idle_route_reminder.observe_pm_needed(self.store, rescan=True),
                             first)
        self.assertEqual(len(calls), 2)
        self.assertEqual({path.name: path.read_bytes()
                          for path in self.store.root.iterdir()}, before)


class ReminderTests(_PmCase):
    def test_a_valid_idle_note_does_not_silence_a_route_with_a_task_needing_the_pm(self):
        self._only_codex()
        self._raw_task()
        self._note()
        # The note alone keeps the route quiet ...
        self.assertEqual(idle_route_notes.pending(self.store, rescan=True)[2], [])
        # ... but a Task needing the PM makes the read remind the route.
        first = self._read()
        self.assertEqual(first.idle_reminders, (CODEX,))
        self.assertIs(first['idle_route_notes'][0]['valid'], True)
        self.assertEqual(sorted(idle_route_notes._load(self.store)['reminders']), [CODEX])
        # At most once per 30 minutes, whether or not a note exists.
        self.assertEqual(self._read().idle_reminders, ())
        self.clock[0] += timedelta(minutes=30)
        self._note()
        self.assertEqual(self._read().idle_reminders, (CODEX,))

    def test_the_wait_returns_for_such_a_route_and_stays_quiet_without_one(self):
        self._only_codex()
        self._raw_task(completion=False)
        self._note()
        result, sleeps = self._wait(timeout=4)
        self.assertIs(result['timed_out'], True)
        self.assertEqual(sleeps, 2)
        self.assertNotIn('pm_needed', result)

        self._raw_task()
        self._note()
        result, sleeps = self._wait(timeout=4)
        self.assertIs(result['timed_out'], False)
        self.assertEqual(sleeps, 0)
        self.assertEqual(result['pm_needed'][0]['worker'], CODEX)

    def test_the_wait_returns_again_once_the_reminder_limit_has_passed(self):
        self._only_codex()
        self._raw_task()
        self._note()
        self._read()
        self.assertEqual(self._read().idle_reminders, ())

        def thirty_minutes_later():
            self.clock[0] += timedelta(minutes=30)
            # A fresh valid note: only the Task needing the PM makes it due.
            self._note()

        result, sleeps = self._wait(thirty_minutes_later, timeout=8)
        self.assertIs(result['timed_out'], False)
        self.assertEqual(sleeps, 1)
        self.assertEqual(sorted(idle_route_notes._load(self.store)['reminders']), [CODEX])

    def test_a_route_that_is_not_idle_is_not_reminded_for_it(self):
        self._only_codex()
        self._raw_task()
        # A live run holds the route: it is busy, not idle.
        self._pending_task('codex', session=self.other_session)
        inbox = self._read()
        self.assertEqual(inbox.idle_reminders, ())
        self.assertEqual(inbox['pm_needed'][0]['worker'], CODEX)
        self.assertNotIn(CODEX, inbox['developer_routes']['idle'])


class WakeTests(_PmCase):
    def test_a_standing_task_does_not_wake_a_wake_on_new_wait(self):
        self._only_codex()
        self._raw_task()
        result, _sleeps = self._wait(wake_on_new=True)
        self.assertIs(result['timed_out'], True)
        self.assertEqual(result['wake_reason'], {'kind': 'TIMEOUT'})
        self.assertEqual(len(result['pm_needed'][0]['tasks']), 1)

    def test_a_newly_needed_task_wakes_it(self):
        self._only_codex()
        self._raw_task()
        added = []
        result, sleeps = self._wait(lambda: added.append(self._raw_task()),
                                    wake_on_new=True)
        self.assertIs(result['timed_out'], False)
        self.assertEqual(sleeps, 1)
        self.assertEqual(result['wake_reason'], {
            'kind': 'PM_NEEDED', 'worker': CODEX, 'task_id': added[0],
            'code': 'DEVELOPER_ATTENTION'})

    def test_a_standing_task_does_not_hide_another_wake_reason(self):
        # A route that becomes idle still wakes the wait, with its own reason.
        self.policy = {route: 'OWNER_PAUSED' for route in ROUTES}
        self._raw_task()
        result, _sleeps = self._wait(self.policy.clear, wake_on_new=True)
        self.assertEqual(result['wake_reason']['kind'], 'ROUTE_IDLE')


if __name__ == '__main__':
    unittest.main()
