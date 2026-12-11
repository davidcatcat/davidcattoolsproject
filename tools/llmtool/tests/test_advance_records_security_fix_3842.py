"""#3842: advance records a COMPLETED security FIX claim itself.

PRs #3819 (v95), #3831 (v91) and #3807 (v94) on 2026-12-08: the bound security
claim ended COMPLETED with verdict FIX, task advance and task drive stopped
REVIEW_SECURITY_NOT_PASS, and task repair refused REVIEW_FAIL_EVENT_MISSING
until a manual ``task review-result --version 9N`` wrote the REVIEWER event.

Every id, digest and head is a placeholder. GitHub reads are injected, the
Task store lives in a temporary directory, and no Reviewer or Developer is
started.
"""

import contextlib
import io
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from llmtool import (
    review_repair,
    review_result,
    task_advance,
    task_store,
    task_submission_cli,
)
from llmtool.errors import LLMToolError
import worker_policy_fixture

try:
    from tests.test_security_review_bound_dispatch_3628 import (  # noqa: F401
        EXECUTOR, HEAD, NEW_HEAD, PR, RUN, STAMP, TASK, _make_task_record,
        _verdict_text, setUpModule, tearDownModule)
except ImportError:
    from test_security_review_bound_dispatch_3628 import (  # noqa: F401
        EXECUTOR, HEAD, NEW_HEAD, PR, RUN, STAMP, TASK, _make_task_record,
        _verdict_text, setUpModule, tearDownModule)


NOT_PASS = task_advance.REVIEW_SECURITY_NOT_PASS
PR_SNAPSHOT = {'number': PR, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False}
D6 = {'root': '/repo/worktree', 'task_id': EXECUTOR, 'result_head': HEAD,
      'recorded_result_head': HEAD, 'registered_result_head': HEAD, 'dirty': False}


def _github_get(path):
    """Exact-head GitHub reads for this PR; anything else is a test error."""
    if path == f'commits/{HEAD}/check-runs?per_page=100':
        return {'total_count': 1, 'check_runs': [{
            'id': 1, 'name': 'check (Linux 3.14)', 'head_sha': HEAD,
            'status': 'completed', 'conclusion': 'success'}]}
    if path == f'pulls/{PR}/files?per_page=100':
        return [{'filename': 'tools/llmtool/llmtool/review_dispatch.py'}]
    if path.startswith(f'issues/{PR}/comments'):
        return []
    raise AssertionError(f'unexpected read: {path}')


def _no_github(path):
    raise AssertionError(f'a security result must not read GitHub: {path}')


class _AdvanceStore:
    """The real temporary TaskStore, seen through the narrow advance test surface."""

    def __init__(self, real):
        self.real = real
        self.root = real.root

    def get(self, task_id):
        return self.real.get(task_id)

    def record_completion_event(self, *args, **kwargs):
        return self.real.record_completion_event(*args, **kwargs)


def _seed(store, *, verdict='FIX', state='COMPLETED', version=91, executor=EXECUTOR):
    """Create the Task and one bound security claim at HEAD."""
    record = store.create(_make_task_record(profile='agy'))
    digest = record['task_binding']['contract_digest']
    claimed = {
        'executor_task': executor, 'pr': PR, 'head_sha': HEAD,
        'version': version, 'state': 'CLAIMED',
        'reviewer_task': 'reviewer-' + '1' * 20,
        'native_session_id': None, 'account_mode': 'ROLES',
        'claimed_at': STAMP, 'updated_at': STAMP,
        'review_kind': 'security',
    }
    record = store.compare_and_update(
        TASK, expected={'record_sha256': record['record_sha256']},
        review_dispatch_claim=[claimed])
    if state == 'CLAIMED':
        return record
    text = _verdict_text(task_id=TASK, digest=digest,
                         verdict='PASS' if verdict == 'PASS' else 'FAIL',
                         version=version, kind='security')
    completed = dict(
        claimed, state='COMPLETED', native_session_id='thread-1',
        review_result={'task_id': TASK, 'run_id': RUN, 'contract_digest': digest,
                       'head': HEAD, 'verdict': verdict, 'review_text': text})
    return store.compare_and_update(
        TASK, expected={'record_sha256': record['record_sha256']},
        review_dispatch_claim=[completed])


FORMAL_PASS_EVENT = {
    # The recorded formal PASS at HEAD (placeholder id), as advance reads it.
    'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
    'outcome': 'REVIEW_PASS', 'event_id': 'f' * 32, 'review_kind': 'formal'}


def _seed_late(store, *, verdict='FIX', state='COMPLETED', version=91):
    """Security v92 F1: a formal v1 PASS at HEAD, then a later security claim.

    The store accepts one claim change per update (append one CLAIMED claim, or
    move one CLAIMED claim on), so the claims are written in their real order.
    """
    record = store.create(_make_task_record(profile='agy'))
    digest = record['task_binding']['contract_digest']
    base = {'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
            'state': 'CLAIMED', 'native_session_id': None, 'account_mode': 'ROLES',
            'claimed_at': STAMP, 'updated_at': STAMP}
    formal = dict(base, version=1, reviewer_task='reviewer-' + '0' * 20,
                  review_kind='formal')
    security = dict(base, version=version, reviewer_task='reviewer-' + '1' * 20,
                    review_kind='security')

    def update(claims):
        nonlocal record
        record = store.compare_and_update(
            TASK, expected={'record_sha256': record['record_sha256']},
            review_dispatch_claim=claims)
        return record

    update([formal])
    formal_done = dict(
        formal, state='COMPLETED', native_session_id='thread-0',
        review_result={'task_id': TASK, 'run_id': RUN, 'contract_digest': digest,
                       'head': HEAD, 'verdict': 'PASS',
                       'review_text': _verdict_text(task_id=TASK, digest=digest,
                                                    verdict='PASS', version=1,
                                                    kind='formal')})
    update([formal_done])
    update([formal_done, security])
    if state != 'COMPLETED':
        return record
    text = _verdict_text(task_id=TASK, digest=digest,
                         verdict='PASS' if verdict == 'PASS' else 'FAIL',
                         version=version, kind='security')
    security_done = dict(
        security, state='COMPLETED', native_session_id='thread-1',
        review_result={'task_id': TASK, 'run_id': RUN, 'contract_digest': digest,
                       'head': HEAD, 'verdict': verdict, 'review_text': text})
    return update([formal_done, security_done])


def _planned_record_step():
    """The whole plan_advance answer for the result-recording step.

    plan_advance always wraps the step in its advisory plan envelope
    (``task_id``, ``plan``, ``advisory``); nothing else is expected.
    """
    return {'task_id': TASK, 'plan': True, 'advisory': True,
            'step': 'RECORD_REVIEW_RESULT', 'codes': []}


def _manual_review_result(store, version=91):
    """What the PM ran on 2026-12-08: ``task review-result --version 9N``."""
    args = Namespace(task_id=TASK, executor_task=EXECUTOR, pr=PR, version=version)
    with contextlib.redirect_stdout(io.StringIO()):
        task_submission_cli.run_task_review_result(args, store=store, github_get=_no_github)


def _reviewer_events(store):
    return [event for event in store.get(TASK).get('completion_events', [])
            if type(event) is dict and event.get('source') == 'REVIEWER']


def _without_times(event):
    return {key: value for key, value in event.items() if not key.endswith('_at')}


def _snapshots(outcomes=()):
    stack = contextlib.ExitStack()
    stack.enter_context(mock.patch.object(task_advance, '_d6_snapshot',
                                          return_value=dict(D6)))
    stack.enter_context(mock.patch.object(task_advance, '_pr_snapshot',
                                          return_value=dict(PR_SNAPSHOT)))
    stack.enter_context(mock.patch.object(task_advance, '_review_outcomes',
                                          return_value=[dict(item) for item in outcomes]))
    # The exact-head test gate is not under test here: the head is ready for review.
    stack.enter_context(mock.patch.object(task_advance, '_pre_review_action',
                                          return_value='DISPATCH_REVIEW'))
    return stack


class AdvanceRecordsSecurityFixTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.policy_path = worker_policy_fixture.install(self)
        self.real = task_store.TaskStore(Path(self.temp.name).resolve() / 'tasks')
        self.store = _AdvanceStore(self.real)

    def _other_store(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return task_store.TaskStore(Path(temp.name).resolve() / 'tasks')

    def _advance(self, repair_call=None, outcomes=(), **options):
        """One real advance; the Reviewer dispatch and the review repair are injected.

        Every review repair advance starts is kept in ``self.repairs`` with the
        recorded REVIEWER events visible at the moment it starts.
        """
        dispatched = []
        if not hasattr(self, 'repairs'):
            self.repairs = []

        def dispatch(**kwargs):
            dispatched.append(kwargs)
            return {'state': 'DISPATCHED'}

        def repair(**kwargs):
            self.repairs.append({'kwargs': kwargs,
                                 'events': _reviewer_events(self.real)})
            if repair_call is not None:
                return repair_call(**kwargs)
            return {'attempt': 1, 'repair_task_id': 'repair-placeholder'}

        with _snapshots(outcomes):
            result = task_advance.advance(
                task_id=TASK, store=self.store, pr_number=PR, github_get=_github_get,
                dispatch_review_call=dispatch, repair_review_call=repair, **options)
        self.assertEqual(dispatched, [])
        return result

    def _plan(self, outcomes=()):
        with _snapshots(outcomes):
            return task_advance.plan_advance(
                task_id=TASK, store=self.store, pr_number=PR, github_get=_github_get)

    def _plan_before_3842(self, outcomes=()):
        """The plan with the #3842 recording turned off (the behaviour on main)."""
        with mock.patch.object(task_advance, '_unrecorded_security_fix_claim',
                               return_value=None):
            return self._plan(outcomes)

    def _repair(self, *, head_side_effect, pm_guidance=None):
        """The repair command's call (`task repair`, run_task_repair), provider injected."""
        packets = []

        def recorder(*, task, developer, packet, attempt, store, repair_task_id):
            packets.append(packet)
            return {'task_id': repair_task_id}

        guidance = {} if pm_guidance is None else {'pm_guidance': pm_guidance}
        with mock.patch.object(review_repair.worker_dispatch, 'evaluate',
                               return_value=SimpleNamespace(allowed=True,
                                                            reason_code='ALLOWED')), \
                mock.patch.object(review_repair, '_current_d6_head',
                                  side_effect=head_side_effect):
            result = review_repair.repair_review(
                store=self.real, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                current_head=HEAD, auto_review=True,
                review_dispatcher=lambda **kwargs: {'state': 'COMPLETED',
                                                    'version': kwargs['version']},
                repair_task_recorder=recorder,
                dispatch_adapter=lambda **_kw: {'state': 'DISPATCHED'},
                **guidance)
        return result, packets

    # A1: the plan and the real advance take the result-recording step. Since
    # #4045 the advance ends there; the PM starts the repair (`task repair`).

    def test_plan_names_the_result_recording_step(self):
        for verdict in ('FIX', 'FAIL'):
            with self.subTest(verdict=verdict):
                self.real = self._other_store()
                self.store = _AdvanceStore(self.real)
                _seed(self.real, verdict=verdict)
                self.assertEqual(self._plan_before_3842()['step'], NOT_PASS)
                planned = self._plan()
                self.assertEqual(planned['step'], 'RECORD_REVIEW_RESULT', planned)
                self.assertEqual(planned['codes'], [])
                self.assertEqual(_reviewer_events(self.real), [])

    def test_advance_records_the_fix_and_starts_no_repair(self):
        # #4045 A1: the call ends at the recording step, as a formal FAIL does.
        _seed(self.real)
        result = self._advance()
        self.assertEqual(result['step'], 'RECORD_REVIEW_RESULT', result)
        self.assertEqual(result['next'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(result['codes'], [])
        recorded = result['security_review_result']
        self.assertEqual(recorded['state'], 'REVIEW_FAIL')
        self.assertIs(recorded['created'], True)
        self.assertEqual(recorded['version'], 91)
        self.assertEqual(result['result'], recorded)
        events = _reviewer_events(self.real)
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event['event_id'], recorded['event_id'])
        self.assertEqual(event['review_kind'], 'security')
        self.assertEqual(event['session_id'], 'secreview-' + event['event_id'])
        self.assertEqual(event['source_sha'], HEAD)
        self.assertEqual(event['state'], 'PENDING')
        self.assertEqual(self.repairs, [])

    def test_later_plain_advance_names_the_repair_command(self):
        """#4045 A4: the refusal keeps its code and names the repair command.

        The first call records the FIX and starts nothing. The second sees the
        recorded FIX, refuses with the unchanged code, starts no repair and
        names `task repair` as the next step.
        """
        _seed(self.real)
        first = self._advance()
        self.assertEqual(first['step'], 'RECORD_REVIEW_RESULT', first)
        second = self._advance()
        self.assertEqual(second['step'], NOT_PASS, second)
        self.assertEqual(second['codes'], [NOT_PASS])
        command = f'llmtool task repair {TASK} --executor-task {EXECUTOR} --pr {PR}'
        self.assertEqual(second['next'], command)
        self.assertEqual(second['result']['repair_command'], command)
        self.assertIn(command, second['result']['next_step'])
        self.assertIn('--guidance', second['result']['next_step'])
        self.assertIn(command, second['result']['message'])
        self.assertNotIn('security_review_result', second)
        self.assertEqual(self.repairs, [])
        self.assertEqual(len(_reviewer_events(self.real)), 1)

    def test_recording_refusal_starts_no_repair(self):
        _seed(self.real)

        def refuse(**_kwargs):
            error = LLMToolError('REVIEW_RESULT_INVALID: placeholder refusal')
            error.review_dispatch_code = 'REVIEW_RESULT_INVALID'
            raise error

        result = self._advance(record_review_result_call=refuse)
        self.assertEqual(result['step'], 'RECORD_REVIEW_RESULT', result)
        self.assertEqual(result['codes'], ['REVIEW_RESULT_INVALID'])
        self.assertNotIn('security_review_result', result)
        self.assertEqual(self.repairs, [])
        self.assertEqual(_reviewer_events(self.real), [])

    # A2: the recorded event equals the manual task review-result event.

    def test_recorded_event_equals_the_manual_review_result_event(self):
        _seed(self.real)
        self._advance()
        manual_store = self._other_store()
        _seed(manual_store)
        _manual_review_result(manual_store)
        by_advance = _reviewer_events(self.real)
        by_manual = _reviewer_events(manual_store)
        self.assertEqual(len(by_advance), 1)
        self.assertEqual(len(by_manual), 1)
        self.assertEqual(_without_times(by_advance[0]), _without_times(by_manual[0]))
        # The manual command after advance finds the same event and adds none.
        recorded = review_result.record_review_result(
            store=self.real, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
            version=91, github_get=_no_github)
        self.assertIs(recorded['created'], False)
        self.assertEqual(recorded['event_id'], by_advance[0]['event_id'])
        self.assertEqual(len(_reviewer_events(self.real)), 1)

    # A3: task repair no longer refuses REVIEW_FAIL_EVENT_MISSING.

    def test_repair_is_refused_before_and_accepted_after_advance_records(self):
        # #4045 A2: after the recording advance, the PM's repair command starts
        # the security repair, without guidance and with it.
        guidance_text = 'Repair finding F1 only and keep the public names.'
        for guidance in (None, guidance_text):
            with self.subTest(guidance=guidance):
                self.real = self._other_store()
                self.store = _AdvanceStore(self.real)
                self.repairs = []
                _seed(self.real)
                with self.assertRaises(LLMToolError) as before:
                    self._repair(head_side_effect=lambda *_a, **_k: HEAD)
                self.assertEqual(getattr(before.exception, 'review_repair_code', None),
                                 'REVIEW_FAIL_EVENT_MISSING')
                recorded = self._advance()
                self.assertEqual(recorded['step'], 'RECORD_REVIEW_RESULT', recorded)
                self.assertEqual(self.repairs, [])
                outcome, packets = self._repair(head_side_effect=[HEAD, NEW_HEAD],
                                                pm_guidance=guidance)
                self.assertEqual(outcome['attempt'], 1)
                self.assertEqual(len(packets), 1)
                packet = packets[0]
                self.assertEqual(packet['version'], 91)
                self.assertEqual(packet['failed_head'], HEAD)
                if guidance is None:
                    self.assertNotIn('pm_guidance', packet)
                else:
                    self.assertEqual(packet['pm_guidance'], guidance)
                # Only the PM's command started it; advance started nothing.
                self.assertEqual(self.repairs, [])

    # A4: the other security claims plan exactly as before.

    def test_pass_claim_plans_as_before(self):
        _seed(self.real, verdict='PASS')
        before = self._plan_before_3842()
        self.assertEqual(self._plan(), before)
        self.assertEqual(before['step'], 'DISPATCH_REVIEW')
        self.assertEqual(_reviewer_events(self.real), [])

    def test_claim_that_is_not_completed_plans_as_before(self):
        _seed(self.real, state='CLAIMED')
        before = self._plan_before_3842()
        self.assertEqual(self._plan(), before)
        self.assertEqual(before['step'], NOT_PASS)
        self.assertEqual(_reviewer_events(self.real), [])

    def test_fix_claim_with_a_recorded_result_plans_as_before(self):
        _seed(self.real)
        _manual_review_result(self.real)
        events = _reviewer_events(self.real)
        self.assertEqual(len(events), 1)
        before = self._plan_before_3842()
        self.assertEqual(self._plan(), before)
        self.assertEqual(before['step'], NOT_PASS)
        result = self._advance()
        self.assertEqual(result['step'], NOT_PASS, result)
        self.assertEqual(result['codes'][0], NOT_PASS)
        self.assertNotIn('security_review_result', result)
        self.assertEqual(self.repairs, [])
        self.assertEqual(len(_reviewer_events(self.real)), 1)
        self.assertEqual(_reviewer_events(self.real)[0]['event_id'], events[0]['event_id'])

    # Security v92 F1: a security FIX completed after the formal PASS was recorded.

    def test_late_fix_after_formal_pass_plans_the_result_recording_step(self):
        _seed_late(self.real)
        before = self._plan_before_3842(outcomes=[FORMAL_PASS_EVENT])
        self.assertEqual(before['step'], 'RUN_TASK_COMPLETE', before)
        planned = self._plan(outcomes=[FORMAL_PASS_EVENT])
        self.assertEqual(planned, _planned_record_step())
        self.assertEqual(_reviewer_events(self.real), [])

    def test_late_fix_at_integration_step_plans_the_result_recording_step(self):
        _seed_late(self.real)
        with mock.patch.object(task_advance, 'decide',
                               return_value='READY_FOR_INTEGRATION'):
            planned = self._plan(outcomes=[FORMAL_PASS_EVENT])
        self.assertEqual(planned, _planned_record_step())
        self.assertEqual(_reviewer_events(self.real), [])

    def test_late_fix_after_formal_pass_is_recorded_and_starts_no_repair(self):
        # #4045 A1, late case: the call ends at the recording step.
        _seed_late(self.real)
        completions = []

        def completion(*_args, **_kwargs):
            completions.append(True)
            return 0

        result = self._advance(outcomes=[FORMAL_PASS_EVENT],
                               run_task_complete_call=completion)
        self.assertEqual(result['step'], 'RECORD_REVIEW_RESULT', result)
        self.assertEqual(result['next'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(result['codes'], [])
        self.assertEqual(completions, [])
        recorded = result['security_review_result']
        self.assertEqual(recorded['state'], 'REVIEW_FAIL')
        self.assertEqual(recorded['version'], 91)
        events = _reviewer_events(self.real)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['event_id'], recorded['event_id'])
        self.assertEqual(events[0]['review_kind'], 'security')
        self.assertEqual(self.repairs, [])
        # A2 on this path: the event equals the manual task review-result event.
        manual_store = self._other_store()
        _seed_late(manual_store)
        _manual_review_result(manual_store)
        by_manual = _reviewer_events(manual_store)
        self.assertEqual(len(by_manual), 1)
        self.assertEqual(_without_times(events[0]), _without_times(by_manual[0]))
        # A3 on this path: the security FAIL the repair reads is now present.
        packet, _event = review_repair._failed_security_event(
            self.real.get(TASK), executor_task=EXECUTOR, pr_number=PR, store=self.real)
        self.assertEqual(packet['version'], 91)
        self.assertEqual(packet['failed_head'], HEAD)

    def test_late_pass_and_not_completed_plan_as_before(self):
        cases = (('PASS', dict(verdict='PASS')),
                 ('not completed', dict(state='CLAIMED')))
        for label, seed_options in cases:
            with self.subTest(case=label):
                self.real = self._other_store()
                self.store = _AdvanceStore(self.real)
                _seed_late(self.real, **seed_options)
                before = self._plan_before_3842(outcomes=[FORMAL_PASS_EVENT])
                self.assertEqual(before['step'], 'RUN_TASK_COMPLETE', before)
                self.assertEqual(self._plan(outcomes=[FORMAL_PASS_EVENT]), before)
                self.assertEqual(_reviewer_events(self.real), [])

    def test_later_plain_advance_after_late_recorded_fail_names_the_repair_command(self):
        """#4045 A4, late case (security v91 F1).

        After a late security FAIL is recorded following the formal PASS, a
        later plain advance refuses with the unchanged code and names the
        repair command; it takes neither the completion nor the integration
        step and starts no repair.
        """
        command = f'llmtool task repair {TASK} --executor-task {EXECUTOR} --pr {PR}'
        for late_step in ('RUN_TASK_COMPLETE', 'READY_FOR_INTEGRATION'):
            with self.subTest(step=late_step):
                self.real = self._other_store()
                self.store = _AdvanceStore(self.real)
                self.repairs = []
                _seed_late(self.real)
                completions = []

                def completion(*_args, **_kwargs):
                    completions.append(True)
                    return 0

                with mock.patch.object(task_advance, 'decide', return_value=late_step):
                    first = self._advance(outcomes=[FORMAL_PASS_EVENT],
                                          run_task_complete_call=completion)
                    self.assertEqual(first['step'], 'RECORD_REVIEW_RESULT', first)
                    events = _reviewer_events(self.real)
                    self.assertEqual(len(events), 1)
                    planned = self._plan(outcomes=[FORMAL_PASS_EVENT])
                    second = self._advance(outcomes=[FORMAL_PASS_EVENT],
                                           run_task_complete_call=completion)
                self.assertEqual(planned['step'], NOT_PASS, planned)
                self.assertEqual(planned['codes'], [NOT_PASS])
                self.assertEqual(second['step'], NOT_PASS, second)
                self.assertEqual(second['codes'], [NOT_PASS])
                self.assertEqual(second['next'], command)
                self.assertEqual(second['result']['repair_command'], command)
                self.assertIn(command, second['result']['next_step'])
                self.assertIn('--guidance', second['result']['next_step'])
                self.assertIn(command, second['result']['message'])
                self.assertNotIn('security_review_result', second)
                self.assertEqual(completions, [])
                self.assertEqual(self.repairs, [])
                self.assertEqual(_reviewer_events(self.real), events)

    # The helper fails closed on any doubt.

    def test_helper_returns_the_claim_only_for_an_unrecorded_bound_fix(self):
        record = _seed(self.real)
        claim = record['review_dispatch_claim'][0]
        found = task_advance._unrecorded_security_fix_claim(
            record, PR, HEAD, [], self.real, EXECUTOR)
        self.assertEqual(found, claim)
        for label, args in (
                ('other executor', (record, PR, HEAD, [], self.real, 'executor-other')),
                ('other head', (record, PR, NEW_HEAD, [], self.real, EXECUTOR)),
                ('other PR', (record, PR + 1, HEAD, [], self.real, EXECUTOR)),
                ('unreadable events', (record, PR, HEAD, None, self.real, EXECUTOR)),
                ('no record', (None, PR, HEAD, [], self.real, EXECUTOR))):
            with self.subTest(case=label):
                self.assertIsNone(task_advance._unrecorded_security_fix_claim(*args))

    def test_helper_refuses_a_claim_recording_would_refuse(self):
        record = _seed(self.real)
        claim = dict(record['review_dispatch_claim'][0])
        claim['review_result'] = dict(claim['review_result'], review_text='not a verdict')
        tampered = dict(record, review_dispatch_claim=[claim])
        self.assertIsNone(task_advance._unrecorded_security_fix_claim(
            tampered, PR, HEAD, [], self.real, EXECUTOR))

    def test_newest_security_claim_decides(self):
        record = _seed(self.real)
        fix = record['review_dispatch_claim'][0]
        newer = dict(fix, version=92, state='CLAIMED')
        newer.pop('review_result')
        with_newer = dict(record, review_dispatch_claim=[fix, newer])
        self.assertIsNone(task_advance._unrecorded_security_fix_claim(
            with_newer, PR, HEAD, [], self.real, EXECUTOR))


if __name__ == '__main__':
    unittest.main()
