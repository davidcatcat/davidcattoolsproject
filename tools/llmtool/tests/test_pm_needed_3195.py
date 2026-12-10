"""#3195 part A (replan of PR #3228): which Tasks need a PM action.

A Task needs the PM unless its next step is in the one list of automatic or
already-running steps that idle_route_reminder owns. Every other outcome counts
as PM-needed: an unknown or future step code, a missing step, a claim in an
unknown or unfinished state and an unreadable record.

Offline only. The step tests use synthetic Task records (plain dicts) and the
real ``task_advance.decide``; the store tests use a real isolated TaskStore. No
provider, GitHub, Git or process list is used. Synthetic test data only; no
credential-shaped strings are used.
"""

import hashlib
import json
import os
import unittest
import uuid
from datetime import timedelta
from unittest.mock import patch

from llmtool import active_pm_inbox, idle_route_notes, idle_route_reminder
from llmtool import review_dispatch, task_advance
from llmtool.task_store import _json_bytes
import test_idle_route_reminder as fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


TASK = '1' * 32
RUN = '2' * 32
CHILD = '3' * 32
HEAD = 'a' * 40
PR = 123
EXECUTOR = 'synthetic-d6'
LISTED = ('DEVELOPER_RUNNING', 'DISPATCH_REVIEW', 'PUBLISH', 'RUN_REMOTE_TEST',
          'WAITING_REPAIR')
PM_STEPS = ('RECORD_REVIEW_RESULT', 'NEEDS_ATTENTION', 'WAITING_OWNER')


def _record(**changes):
    """A synthetic Task record whose Developer answered and whose PR is published."""
    record = {
        'task_id': TASK, 'run_id': RUN,
        'developer': {'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED',
                      'read_paths': [], 'write_paths': []},
        'published_pr': {'pr': PR, 'head_sha': HEAD},
    }
    record.update(changes)
    return record


def _claim(**changes):
    return dict({'pr': PR, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED'}, **changes)


def _event(outcome='REVIEW_FAIL', **changes):
    return dict({'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': outcome, 'event_id': 'e' * 32}, **changes)


def _repair(**changes):
    return dict({'repair_task_id': CHILD, 'pr': PR, 'head_sha': HEAD, 'state': 'DISPATCHED',
                 'family': 'pr-%d' % PR, 'attempt': 1}, **changes)


def _child(state, profile='claude'):
    return {'task_id': CHILD, 'developer': {'provider_profile': profile, 'state': state}}


def _reader(children=None):
    """A read_child that serves the given records and raises for any other Task."""
    found = {} if children is None else children

    def read(task_id):
        return found[task_id]

    return read


def _receipt(result, **changes):
    value = dict({'task_id': TASK, 'run_id': RUN, 'executor_task': EXECUTOR,
                  'source_sha': HEAD, 'result': result, 'modules': ['test_synthetic']},
                 **changes)
    value['receipt_digest'] = hashlib.sha256(_json_bytes(value)).hexdigest()
    return value


def _remote(**changes):
    """A record bound to an executor Task, as a remote test needs."""
    record = _record(completion={'executor_task_id': EXECUTOR})
    record.update(changes)
    return record


def _outcome(result, **changes):
    return dict({'executor_task': EXECUTOR, 'sha': HEAD, 'result': result}, **changes)


class StepListTests(unittest.TestCase):
    def test_the_module_owns_one_explicit_list(self):
        self.assertEqual(idle_route_reminder.AUTOMATIC_OR_RUNNING_STEPS, frozenset(LISTED))

    def test_a_listed_step_does_not_need_the_pm(self):
        for step in LISTED:
            with self.subTest(step=step):
                self.assertFalse(idle_route_reminder.step_needs_pm(step))

    def test_an_unknown_future_or_missing_step_needs_the_pm(self):
        for step in ('A_FUTURE_STEP', 'UNKNOWN', '', None, 7, ['PUBLISH'], 'publish'):
            with self.subTest(step=step):
                self.assertTrue(idle_route_reminder.step_needs_pm(step))

    def test_record_review_result_needs_attention_and_waiting_owner_need_the_pm(self):
        for step in PM_STEPS:
            with self.subTest(step=step):
                self.assertTrue(idle_route_reminder.step_needs_pm(step))
                self.assertNotIn(step, idle_route_reminder.AUTOMATIC_OR_RUNNING_STEPS)

    def test_a_synthetic_unknown_next_step_code_is_pm_needed(self):
        with patch.object(task_advance, 'decide', return_value='A_FUTURE_STEP'):
            self.assertTrue(idle_route_reminder.needs_pm(_record(), _reader()))

    def test_a_missing_next_step_is_pm_needed(self):
        with patch.object(task_advance, 'decide', return_value=None):
            self.assertTrue(idle_route_reminder.needs_pm(_record(), _reader()))

    def test_each_listed_step_is_not_pm_needed_for_a_task(self):
        for step in LISTED:
            with self.subTest(step=step), patch.object(
                    task_advance, 'decide', return_value=step):
                self.assertFalse(idle_route_reminder.needs_pm(_record(), _reader()))

    def test_each_pm_step_is_pm_needed_for_a_task(self):
        for step in PM_STEPS:
            with self.subTest(step=step), patch.object(
                    task_advance, 'decide', return_value=step):
                self.assertTrue(idle_route_reminder.needs_pm(_record(), _reader()))

    def test_an_unreadable_record_is_pm_needed(self):
        for record in (None, [], 'record', _record(developer='x'),
                       _record(published_pr={'pr': 'x', 'head_sha': HEAD}),
                       _record(published_pr={'pr': PR, 'head_sha': 'short'}),
                       _record(review_repair_claims='x'), _record(completion_events='x'),
                       _record(review_dispatch_claim='x'),
                       _record(review_dispatch_claim=[7])):
            with self.subTest(record=record):
                self.assertTrue(idle_route_reminder.needs_pm(record, _reader()))

    def test_a_decision_that_raises_is_pm_needed(self):
        with patch.object(task_advance, 'decide', side_effect=RuntimeError('synthetic')):
            self.assertTrue(idle_route_reminder.needs_pm(_record(), _reader()))


class RecordStepTests(unittest.TestCase):
    """Next steps taken from a synthetic record by the real decision function."""

    def step(self, record, children=None):
        return idle_route_reminder.task_step(record, _reader(children))

    def needs(self, record, children=None):
        return idle_route_reminder.needs_pm(record, _reader(children))

    def test_a_running_developer_is_not_pm_needed(self):
        for state in ('DEVELOPER_PENDING', 'DEVELOPER_DISPATCHING'):
            with self.subTest(state=state):
                record = _record(developer={'provider_profile': 'codex', 'state': state})
                self.assertEqual(self.step(record), 'DEVELOPER_RUNNING')
                self.assertFalse(self.needs(record))

    def test_an_unconfirmed_outcome_unknown_run_still_holds_its_route(self):
        record = _record(developer={'provider_profile': 'codex',
                                    'state': 'DEVELOPER_OUTCOME_UNKNOWN'})
        self.assertEqual(self.step(record), 'DEVELOPER_RUNNING')

    def test_a_finished_developer_run_that_needs_a_decision_is_pm_needed(self):
        for state, extra in (('DEVELOPER_UNAVAILABLE', {}),
                             ('DEVELOPER_OUTPUT_REJECTED', {}), ('BLOCKED', {}),
                             ('DEVELOPER_OUTCOME_UNKNOWN',
                              {'execution': {'cleanup_status': 'CONFIRMED'}})):
            with self.subTest(state=state):
                record = _record(developer=dict(
                    {'provider_profile': 'codex', 'state': state}, **extra))
                self.assertEqual(self.step(record), 'DEVELOPER_ATTENTION')
                self.assertTrue(self.needs(record))

    def test_an_unpublished_result_is_published_automatically(self):
        record = _record()
        del record['published_pr']
        self.assertEqual(self.step(record), 'PUBLISH')
        self.assertFalse(self.needs(record))

    def test_a_published_head_with_no_claim_runs_its_remote_test_automatically(self):
        self.assertEqual(self.step(_record()), 'RUN_REMOTE_TEST')
        self.assertFalse(self.needs(_record()))

    def test_a_finished_task_is_not_pm_needed(self):
        for changes in ({'abandonment': {'reason': 'synthetic'}},
                        {'lineage': {'state': 'CLOSED'}}, {'lineage': {'state': 'DROPPED'}},
                        {'merge_attempt': {'state': 'MERGED', 'pr': PR}}):
            with self.subTest(changes=changes):
                record = _record(developer={'provider_profile': 'codex',
                                            'state': 'DEVELOPER_UNAVAILABLE'}, **changes)
                self.assertFalse(self.needs(record))

    # PR #3228 review findings, one named test each.

    def test_record_review_result_is_pm_needed(self):
        for state in ('COMPLETED', 'DISPATCHED'):
            with self.subTest(state=state):
                record = _record(review_dispatch_claim=[_claim(state=state)])
                self.assertEqual(self.step(record), 'RECORD_REVIEW_RESULT')
                self.assertTrue(self.needs(record))

    def test_a_completed_review_claim_with_no_recorded_reviewer_event_is_pm_needed(self):
        record = _record(review_dispatch_claim=[_claim(state='COMPLETED')],
                         completion_events=[])
        self.assertTrue(self.needs(record))
        # A reviewer event of another head or version is not this claim's verdict.
        record = _record(review_dispatch_claim=[_claim(state='COMPLETED')],
                         completion_events=[_event(source_sha='b' * 40), _event(version=2)])
        self.assertEqual(self.step(record), 'RECORD_REVIEW_RESULT')
        self.assertTrue(self.needs(record))

    def test_a_remote_test_receipt_that_needs_attention_is_pm_needed(self):
        for result, extra in (('SHA_MISMATCH', {}),
                              ('FAIL', {'ran_total': 0, 'failures': []})):
            with self.subTest(result=result):
                record = _remote(remote_test_receipts=[_receipt(result, **extra)])
                self.assertEqual(self.step(record), 'NEEDS_ATTENTION')
                self.assertTrue(self.needs(record))

    def test_a_repeated_remote_test_timeout_is_pm_needed(self):
        once = _remote(remote_test_outcomes=[_outcome('TIMEOUT')])
        self.assertEqual(self.step(once), 'RUN_REMOTE_TEST')
        self.assertFalse(self.needs(once))
        twice = _remote(remote_test_outcomes=[_outcome('TIMEOUT')] * 2)
        self.assertEqual(self.step(twice), 'WAITING_OWNER')
        self.assertTrue(self.needs(twice))

    def test_a_repeated_unreachable_runner_is_pm_needed(self):
        unreachable = _outcome('UNAVAILABLE', code='SSH_UNAVAILABLE')
        once = _remote(remote_test_outcomes=[unreachable])
        self.assertEqual(self.step(once), 'RUN_REMOTE_TEST')
        self.assertFalse(self.needs(once))
        twice = _remote(remote_test_outcomes=[unreachable] * 2)
        self.assertEqual(self.step(twice), 'WAITING_OWNER')
        self.assertTrue(self.needs(twice))

    def test_an_unreadable_child_with_a_failed_claim_is_pm_needed(self):
        for child in (None, 'unreadable'):
            with self.subTest(child=child):
                record = _record(
                    review_dispatch_claim=[_claim()], completion_events=[_event()],
                    review_repair_claims=[_repair(state='FAILED')])
                children = {} if child is None else {CHILD: child}
                self.assertEqual(self.step(record, children), 'REPAIR_CLAIM_NOT_LIVE')
                self.assertTrue(self.needs(record, children))

    def test_an_unreadable_task_is_pm_needed(self):
        # The store scan keeps this fail-closed; see StoreTests for the inbox view.
        self.assertTrue(self.needs(_record(developer={'provider_profile': 'codex'})))

    # Claim-state edge cases: each fails toward showing the Task.

    def test_a_completed_claim_is_shown(self):
        for events, repairs in (
                ([], []),
                ([_event('REVIEW_BLOCKED')], []),
                ([_event('REVIEW_PASS')], []),
                ([_event(findings_count=0)], []),
                ([_event()], [])):
            with self.subTest(events=events):
                record = _record(review_dispatch_claim=[_claim()],
                                 completion_events=events, review_repair_claims=repairs)
                self.assertTrue(self.needs(record))

    def test_a_refused_claim_is_shown(self):
        reason = sorted(review_dispatch.REVIEW_FAILURE_REASONS)[0]
        for claim in (_claim(state='UNKNOWN', failure_reason=reason),
                      _claim(state='UNKNOWN'), _claim(state='CLAIMED'),
                      _claim(state='DISPATCHED', failure_reason=reason)):
            with self.subTest(claim=claim):
                self.assertTrue(self.needs(_record(review_dispatch_claim=[claim])))
        self.assertEqual(
            self.step(_record(review_dispatch_claim=[
                _claim(state='UNKNOWN', failure_reason=reason)])),
            'REVIEW_CLAIM_REFUSED')

    def test_a_failed_claim_is_shown(self):
        review = _record(review_dispatch_claim=[_claim(state='FAILED')])
        self.assertEqual(self.step(review), 'REVIEW_CLAIM_STATE_UNKNOWN')
        self.assertTrue(self.needs(review))
        for child in (_child('DEVELOPER_RESPONDED'), _child('DEVELOPER_DISPATCHING')):
            with self.subTest(child=child['developer']['state']):
                repair = _record(
                    review_dispatch_claim=[_claim()], completion_events=[_event()],
                    review_repair_claims=[_repair(state='FAILED')])
                self.assertTrue(self.needs(repair, {CHILD: child}))

    def test_more_than_one_claim_on_one_head_is_shown(self):
        # #3419: claims with distinct versions have one current claim, as in decide;
        # two claims sharing the deciding version stay ambiguous.
        record = _record(review_dispatch_claim=[_claim(version=2), _claim(version=2)],
                         completion_events=[_event(version=2)])
        self.assertEqual(self.step(record), 'REVIEW_CLAIMS_AMBIGUOUS')
        self.assertTrue(self.needs(record))
        # A claim of an older head does not make the current head ambiguous.
        older = _record(review_dispatch_claim=[_claim(head_sha='b' * 40), _claim()],
                        completion_events=[_event()],
                        review_repair_claims=[_repair()])
        self.assertEqual(self.step(older, {CHILD: _child('DEVELOPER_DISPATCHING')}),
                         'WAITING_REPAIR')

    def test_an_unreadable_repair_child_is_shown(self):
        record = _record(review_dispatch_claim=[_claim()], completion_events=[_event()],
                         review_repair_claims=[_repair()])
        for children in ({}, {CHILD: 'unreadable'}, {CHILD: None}):
            with self.subTest(children=children):
                self.assertEqual(self.step(record, children),
                                 'REPAIR_TASK_RECORD_UNAVAILABLE')
                self.assertTrue(self.needs(record, children))
        missing = _record(review_dispatch_claim=[_claim()], completion_events=[_event()],
                          review_repair_claims=[_repair(repair_task_id=None)])
        self.assertTrue(self.needs(missing, {}))

    def test_an_unreadable_repair_child_is_shown_before_any_review_claim(self):
        record = _record(review_repair_claims=[_repair()])
        self.assertTrue(self.needs(record, {}))

    def test_an_unknown_claim_state_is_shown(self):
        for state in ('SOMETHING_NEW', '', None, 7, ['COMPLETED']):
            with self.subTest(state=state):
                review = _record(review_dispatch_claim=[_claim(state=state)],
                                 completion_events=[_event()])
                self.assertTrue(self.needs(review))
                repair = _record(
                    review_dispatch_claim=[_claim()], completion_events=[_event()],
                    review_repair_claims=[_repair(state=state)])
                self.assertTrue(self.needs(repair, {CHILD: _child('DEVELOPER_DISPATCHING')}))

    def test_an_unknown_repair_outcome_is_shown(self):
        record = _record(review_dispatch_claim=[_claim()], completion_events=[_event()],
                         review_repair_claims=[_repair()])
        children = {CHILD: _child('DEVELOPER_OUTCOME_UNKNOWN')}
        self.assertEqual(self.step(record, children), 'REPAIR_OUTCOME_UNKNOWN')
        self.assertTrue(self.needs(record, children))

    def test_a_repair_that_ended_is_shown(self):
        record = _record(review_dispatch_claim=[_claim()], completion_events=[_event()],
                         review_repair_claims=[_repair()])
        for state in ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_OUTPUT_REJECTED'):
            with self.subTest(state=state):
                self.assertTrue(self.needs(record, {CHILD: _child(state)}))

    def test_a_review_with_no_repair_is_shown(self):
        record = _record(review_dispatch_claim=[_claim()], completion_events=[_event()])
        self.assertEqual(self.step(record), 'REPAIR_REVIEW')
        self.assertTrue(self.needs(record))

    def test_a_task_with_a_live_repair_is_not_reported(self):
        record = _record(review_dispatch_claim=[_claim()], completion_events=[_event()],
                         review_repair_claims=[_repair()])
        children = {CHILD: _child('DEVELOPER_DISPATCHING')}
        self.assertEqual(self.step(record, children), 'WAITING_REPAIR')
        self.assertFalse(self.needs(record, children))

    def test_a_live_repair_after_a_failed_remote_test_is_not_reported(self):
        record = _remote(remote_test_receipts=[_receipt(
            'FAIL', ran_total=3, failures=['test_synthetic.Case.test_one'])],
            review_repair_claims=[_repair()])
        children = {CHILD: _child('DEVELOPER_DISPATCHING')}
        self.assertEqual(self.step(record, children), 'WAITING_REPAIR')
        self.assertFalse(self.needs(record, children))

    def test_a_ruling_claim_is_not_a_review_claim_of_the_head(self):
        record = _record(review_dispatch_claim=[_claim(purpose='RULING', state='WEIRD')])
        self.assertEqual(self.step(record), 'RUN_REMOTE_TEST')


class StoreTests(fixture._Case):
    """The scan, the inbox view per route and the reminder, on a real store."""

    def _write_record(self, record):
        path = self.store.root / (record['task_id'] + '.json')
        path.write_text(json.dumps(record), encoding='utf-8')
        os.chmod(path, 0o600)
        return path

    def _replace_record(self, record):
        path = self.store.root / (record['task_id'] + '.json')
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(record), encoding='utf-8')
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)

    def _ended(self, profile, *, session=None, error_code='CODEX_UNAVAILABLE'):
        # A record-only claude Task is never dispatched, so it cannot end here.
        task_id, developer = self._pending_task(profile, session=session)
        self._end(task_id, self._dispatch(task_id, developer), error_code)
        return task_id

    def _needed(self):
        return idle_route_reminder.pm_needed(self.store, rescan=True)

    def test_an_empty_store_has_no_pm_needed_task(self):
        self.assertEqual(self._needed(), {})
        self.assertNotIn('pm_needed', self._read())

    def test_a_running_developer_is_not_reported(self):
        task_id, developer = self._pending_task('codex')
        self.assertEqual(self._needed(), {})
        self._dispatch(task_id, developer)
        self.assertEqual(self._needed(), {})
        self.assertNotIn('pm_needed', self._read())

    def test_the_inbox_shows_per_route_the_tasks_that_need_the_pm(self):
        codex = self._ended('codex')
        gateway = self._ended('gw-agent', session=self.other_session,
                              error_code='DEVELOPER_GW_AGENT_TIMEOUT')
        also_codex = self._ended('codex')
        running, developer = self._pending_task('codex')
        self._dispatch(running, developer)
        inbox = self._read()
        self.assertEqual(inbox['pm_needed'], [
            {'worker': 'codex-developer', 'task_ids': sorted((codex, also_codex))},
            {'worker': 'gw-agent', 'task_ids': [gateway]}])

    def test_the_inbox_view_per_route_does_not_change_the_route_view_or_status(self):
        # Another PM's Task: this PM gets no terminal event for it.
        self._ended('codex', session=self.other_session)
        inbox = self._read()
        self.assertEqual(inbox['developer_routes'],
                         {'idle': fixture.ROUTES, 'excused': [], 'unknown': []})
        self.assertEqual(inbox['status'], 'OK')

    def test_peek_does_not_report_pm_needed_tasks(self):
        self._ended('codex')
        self.assertNotIn('pm_needed', active_pm_inbox.peek_inbox(self.store, self.key))

    def test_an_abandoned_task_is_not_reported(self):
        task_id = self._ended('codex', session=self.other_session)
        self.assertEqual(list(self._needed()), ['codex-developer'])
        self.store.abandon(task_id, pm_session_id='pm-' + self.other_session,
                           reason='Synthetic abandonment')
        self.assertEqual(self._needed(), {})

    def test_an_unreadable_task_in_the_store_scan_is_shown_not_hidden(self):
        valid = self._ended('codex')
        bad = uuid.uuid4().hex
        self._write_record({'task_id': bad,
                            'developer': {'provider_profile': 'codex', 'state': 'NOT_A_STATE'}})
        # The unreadable Task never hides the valid one, and is itself shown.
        self.assertEqual(self._needed(), {'codex-developer': sorted((valid, bad))})
        inbox = self._read()
        self.assertEqual(inbox['status'], 'ATTENTION')
        self.assertGreaterEqual(inbox['unreadable_task_count'], 1)
        self.assertEqual(inbox['developer_routes']['error_code'], fixture.STORE_CODE)
        self.assertEqual(inbox['developer_routes']['unknown'], fixture.ROUTES)
        self.assertEqual(inbox['pm_needed'], [
            {'worker': 'codex-developer', 'task_ids': sorted((valid, bad))}])

    def test_an_unreadable_record_file_does_not_hide_a_valid_pm_needed_task(self):
        valid = self._ended('codex')
        gateway = self._ended('gw-agent', session=self.other_session,
                              error_code='DEVELOPER_GW_AGENT_TIMEOUT')
        bad = uuid.uuid4().hex
        # A record file that is not owner-only cannot be read at all.
        os.chmod(self._write_record({'task_id': bad}), 0o644)
        self.assertEqual(self._needed(), {
            idle_route_reminder.UNATTRIBUTED: [bad],
            'codex-developer': [valid],
            'gw-agent': [gateway]})
        inbox = self._read()
        self.assertEqual(inbox['status'], 'ATTENTION')
        self.assertEqual(inbox['developer_routes']['error_code'], fixture.STORE_CODE)
        self.assertEqual(inbox['pm_needed'], [
            {'worker': 'codex-developer', 'task_ids': [valid]},
            {'worker': 'gw-agent', 'task_ids': [gateway]},
            {'worker': idle_route_reminder.UNATTRIBUTED, 'task_ids': [bad]}])

    def test_an_unreadable_task_alone_is_pm_needed_and_is_never_reminded(self):
        bad = uuid.uuid4().hex
        os.chmod(self._write_record({'task_id': bad}), 0o644)
        self.assertEqual(self._needed(), {idle_route_reminder.UNATTRIBUTED: [bad]})
        inbox = self._read()
        self.assertEqual(inbox['pm_needed'], [
            {'worker': idle_route_reminder.UNATTRIBUTED, 'task_ids': [bad]}])
        self.assertEqual(inbox.idle_reminders, ())

    def test_a_store_that_cannot_be_scanned_is_doubt_not_empty(self):
        with patch.object(self.store, 'task_ids', side_effect=OSError('synthetic')):
            self.assertIsNone(self._needed())

    def test_a_task_that_cannot_be_judged_is_pm_needed_not_skipped(self):
        # It parses, but its claims are of a shape that cannot be judged.
        record = {'task_id': uuid.uuid4().hex, 'run_id': RUN,
                  'developer': {'provider_profile': 'codex', 'state': 'DEVELOPER_RESPONDED'},
                  'published_pr': {'pr': PR, 'head_sha': HEAD},
                  'review_repair_claims': 'not a list'}
        self._write_record(record)
        self.assertEqual(self._needed(), {'codex-developer': [record['task_id']]})

    def test_a_task_without_a_developer_route_is_not_attributed(self):
        self._write_record({'task_id': uuid.uuid4().hex})
        self.assertEqual(self._needed(), {})

    def test_an_open_or_parked_lineage_is_still_pm_needed(self):
        found = []
        for state in ('OPEN', 'PARKED'):
            with self.subTest(state=state):
                task_id = uuid.uuid4().hex
                self._write_record(_record(
                    task_id=task_id, lineage={'state': state},
                    review_dispatch_claim=[_claim()]))
                found.append(task_id)
                self.assertEqual(self._needed(), {'codex-developer': sorted(found)})

    def test_a_stopped_or_failed_final_lineage_is_not_pm_needed(self):
        for state in ('STOPPED', 'FAILED_FINAL'):
            with self.subTest(state=state):
                self._write_record(_record(
                    task_id=uuid.uuid4().hex, lineage={'state': state},
                    review_dispatch_claim=[_claim()]))
                self.assertEqual(self._needed(), {})

    def test_a_task_continued_by_a_newer_task_is_left_out(self):
        older = uuid.uuid4().hex
        self._write_record(_record(
            task_id=older,
            developer={'provider_profile': 'codex',
                       'state': 'DEVELOPER_UNAVAILABLE'}))
        # The first scan keeps the older Task in its per-record memo.
        self.assertEqual(self._needed(), {'codex-developer': [older]})
        newer = uuid.uuid4().hex
        self._write_record(_record(
            task_id=newer, continues=older,
            developer={'provider_profile': 'codex',
                       'state': 'DEVELOPER_UNAVAILABLE'}))
        # The newer record appeared after the first scan; it needs the PM and
        # is listed, while the older Task it continues is not.
        self.assertEqual(self._needed(), {'codex-developer': [newer]})

    def test_a_repair_task_change_is_seen_through_the_unchanged_parent(self):
        parent = _record(
            task_id=uuid.uuid4().hex, review_dispatch_claim=[_claim()],
            completion_events=[_event()],
            review_repair_claims=[_repair(repair_task_id=CHILD)])
        child = dict(_child('DEVELOPER_DISPATCHING'), task_id=CHILD)
        self._write_record(parent)
        self._write_record(child)
        self.assertEqual(self._needed(), {})
        # Only the repair Task changes; the parent file is untouched.
        self._replace_record(dict(child, developer={
            'provider_profile': 'claude', 'state': 'DEVELOPER_UNAVAILABLE'}))
        needed = self._needed()
        self.assertIn(parent['task_id'], needed['codex-developer'])
        self._replace_record(dict(child, developer={
            'provider_profile': 'claude', 'state': 'DEVELOPER_DISPATCHING'}))
        self.assertEqual(self._needed(), {})

    def test_an_unreadable_repair_child_makes_its_parent_pm_needed_in_the_scan(self):
        parent = _record(
            task_id=uuid.uuid4().hex, review_dispatch_claim=[_claim()],
            completion_events=[_event()],
            review_repair_claims=[_repair(state='FAILED')])
        self._write_record(parent)
        self.assertEqual(self._needed(), {'codex-developer': [parent['task_id']]})

    # The reminder: an idle route with such a Task is due even with a valid note.

    def _note(self):
        return idle_route_notes.record(
            self.store, route='codex-developer', kind='NO_ELIGIBLE_WORK',
            reason='Synthetic reason for this idle route.')

    def _earlier_note(self):
        """A valid note stored before the route's Task came to need the PM.

        #3195 child B: ``record`` now refuses a route that holds a PM-needed Task,
        so such a note cannot be recorded with that Task in place. It stays
        reachable: a finished run whose next step was automatic is noted, then
        the Task reaches a PM step and the run identity does not change. The
        store fixture cannot build a valid responded run, so the note is stored
        directly with the identity ``record`` binds (the route's finished runs).
        """
        _view, runs = idle_route_reminder.observe_runs(self.store, rescan=True)
        note = {'kind': 'NO_ELIGIBLE_WORK', 'reason': 'Synthetic reason for this idle route.',
                'reference': None, 'run': runs['codex-developer'],
                'noted_at': idle_route_notes._now().strftime(idle_route_notes._UTC_SECONDS)}

        def change(data):
            data['notes']['codex-developer'] = note
            return True

        idle_route_notes._update(self.store, change)

    def test_a_route_with_a_pm_needed_task_is_reminded_despite_a_valid_note(self):
        self._ended('codex', session=self.other_session)
        self._earlier_note()
        first = self._read()
        self.assertTrue(idle_route_notes.pending(self.store)[1][0]['valid'])
        self.assertIn('codex-developer', first.idle_reminders)
        self.assertIn('codex-developer', idle_route_notes._load(self.store)['reminders'])
        self.assertEqual([item['worker'] for item in first['pm_needed']], ['codex-developer'])
        # The same 30-minute limit applies: no second reminder at once.
        self.assertNotIn('codex-developer', self._read().idle_reminders)

    def test_a_route_with_a_valid_note_and_no_pm_needed_task_is_not_reminded(self):
        task_id = self._ended('codex', session=self.other_session)
        self.store.abandon(task_id, pm_session_id='pm-' + self.other_session,
                           reason='Synthetic abandonment')
        self._note()
        inbox = self._read()
        self.assertNotIn('codex-developer', inbox.idle_reminders)
        self.assertNotIn('pm_needed', inbox)

    def test_the_reminder_returns_after_the_limit(self):
        self._ended('codex', session=self.other_session)
        self._earlier_note()
        self._read()
        later = idle_route_notes._now() + timedelta(minutes=31)
        with patch.object(idle_route_notes, '_now', return_value=later):
            self.assertIn('codex-developer', self._read().idle_reminders)

    def test_a_pm_needed_route_is_due_in_an_unchanged_store_until_reminded(self):
        self._ended('codex', session=self.other_session)
        self._earlier_note()
        routes = idle_route_reminder.observe(self.store)
        self.assertTrue(active_pm_inbox._pm_needed_due(self.store, routes))
        self._read()
        routes = idle_route_reminder.observe(self.store, rescan=False)
        self.assertFalse(active_pm_inbox._pm_needed_due(self.store, routes))

    def test_a_busy_route_with_a_pm_needed_task_is_not_reminded(self):
        self._ended('codex', session=self.other_session)
        running, developer = self._pending_task('codex', session=self.other_session)
        self._dispatch(running, developer)
        inbox = self._read()
        self.assertNotIn('codex-developer', inbox['developer_routes']['idle'])
        self.assertNotIn('codex-developer', inbox.idle_reminders)
        self.assertEqual([item['worker'] for item in inbox['pm_needed']], ['codex-developer'])

    def test_a_reminder_that_cannot_be_stored_reminds_nobody(self):
        self._ended('codex', session=self.other_session)
        self._earlier_note()
        original = idle_route_notes._update
        calls = []

        def update(store, change):
            # The first write is the idle reminders of the read; the next is ours.
            calls.append(change)
            if len(calls) > 1:
                raise OSError('synthetic')
            return original(store, change)

        with patch.object(idle_route_notes, '_update', side_effect=update):
            inbox = self._read()
        self.assertEqual(len(calls), 2)
        self.assertNotIn('codex-developer', inbox.idle_reminders)
        self.assertNotIn('codex-developer', idle_route_notes._load(self.store)['reminders'])

    # The wait wake rule.

    def _wait(self, *steps, timeout=6, wake_on_new=True):
        now = [0.0]
        pending = list(steps)

        def sleep(_seconds):
            now[0] += 2.0
            if pending:
                pending.pop(0)()

        return active_pm_inbox.wait_inbox(
            self.store, self.key, wait=True, timeout=timeout, poll=2.0,
            clock=lambda: now[0], sleep=sleep, wake_on_new=wake_on_new)

    def test_a_standing_pm_needed_task_does_not_wake_a_wait(self):
        task_id = self._ended('codex', session=self.other_session)
        self._read()
        result = self._wait()
        self.assertIs(result['timed_out'], True)
        self.assertEqual(result['wake_reason'], {'kind': 'TIMEOUT'})
        self.assertEqual(result['pm_needed'], [{'worker': 'codex-developer',
                                                'task_ids': [task_id]}])

    def test_a_new_pm_needed_task_wakes_a_wait_for_its_route(self):
        self._ended('codex', session=self.other_session)
        self._read()
        added = []

        def add():
            added.append(self._ended('codex', session=self.other_session))

        result = self._wait(add)
        self.assertIs(result['timed_out'], False)
        self.assertEqual(result['wake_reason'], {
            'kind': 'PM_NEEDED', 'worker': 'codex-developer', 'task_id': added[0]})

    def test_a_route_that_became_idle_keeps_its_own_wake_reason(self):
        task_id, developer = self._pending_task('codex', session=self.other_session)
        running = self._dispatch(task_id, developer)
        self._read()
        result = self._wait(lambda: self._end(task_id, running))
        self.assertEqual(result['wake_reason'], {'kind': 'ROUTE_IDLE',
                                                 'worker': 'codex-developer'})
        self.assertEqual([item['worker'] for item in result['pm_needed']],
                         ['codex-developer'])

    def test_wake_snapshot_and_reason_without_a_pm_needed_view(self):
        snapshot = active_pm_inbox._wake_snapshot({'events': []})
        self.assertEqual(snapshot['pm_needed'], set())
        self.assertIsNone(active_pm_inbox._wake_reason(snapshot, snapshot, snapshot))


if __name__ == '__main__':
    unittest.main()
