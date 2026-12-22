"""#4295: `task advance --test-repair-guidance TEXT` passes PM guidance to a test repair.

A test repair is the repair of a failed remote test, a failed required check or
a failed completion test. With the option, the advance call that opens or
retries one passes the text to the repair function as pm_guidance. Any other
step, a review repair included, refuses ADVANCE_GUIDANCE_NOT_TEST_REPAIR before
any write and takes no step; the plan gives the same answer without a write.
A completion step with no repair claim on the head runs and records as without
the option; the repair of a failed completion test or a failed required check
it opens gets the text, any answer without a repair adds that code and says the
text was not used, and the plan says the use depends on the completion step. A text the repair function refuses is refused with its
own code.

Every record, GitHub read, completion run and repair call is synthetic. No test
runs, no Git write and no network call happens. The guidance texts are plain
prose; no credential-shaped text appears here.
"""

import contextlib
import copy
import hashlib
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from llmtool import repair_policy, review_repair, task_advance, task_submission_cli
from llmtool.cli import parser_for_cli

import review_trust_fixture
import test_completion_test_repair_3494 as completion3494
import test_task_advance as advance_fixture
import test_task_drive_permanent_stop_3490 as drive3490
import worker_policy_fixture
from test_review_repair import EXECUTOR, HEAD as REPAIR_HEAD, PR as REPAIR_PR, TASK as REPAIR_TASK
from test_review_repair import TempTaskStore, _receipt, _record

GUIDANCE = 'Check the empty input case first.\nKeep the existing output format.'
REFUSED = task_advance.ADVANCE_GUIDANCE_NOT_TEST_REPAIR
HEAD = advance_fixture.HEAD
PR_NUMBER = 17
_WRITES = ('put', 'compare_and_update', 'record_completion_event', 'record_published_pr',
           'update')


def setUpModule():
    review_trust_fixture.start_module()
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()
    review_trust_fixture.stop_module()


class _Store:
    """Reads return copies; every write method is recorded and refused."""

    def __init__(self, record):
        self.record = record
        self.writes = []

    def get(self, _task_id):
        return copy.deepcopy(self.record)

    def task_ids(self):
        return [self.record['task_id']]

    def advance_lease(self, _task_id):
        return contextlib.nullcontext()

    def check_external_action(self, _task_id):
        return None

    def __getattr__(self, name):
        if name in _WRITES:
            def write(*_args, **_kwargs):
                self.writes.append(name)
                raise AssertionError(f'unexpected write {name}')
            return write
        raise AttributeError(name)


def _remote_fail_record(**changes):
    return advance_fixture.base_record(remote_test_receipts=[advance_fixture.remote_receipt(
        advance_fixture.base_record(), result='FAIL', excerpt='FAIL: test_example')],
        **changes)


def _dispatched_test_claim(family=f'pr-{PR_NUMBER}-ec2'):
    return {'executor_task': 'executor-1', 'pr': PR_NUMBER, 'head_sha': HEAD,
            'version': 1, 'attempt': 1, 'family': family, 'state': 'DISPATCHED',
            'repair_task_id': '4' * 32, 'comment_id': None, 'packet_sha256': '5' * 64,
            'claimed_at': '2026-12-03T01:00:00Z'}


def _review_fail_record():
    claim = {'executor_task': 'executor-1', 'pr': PR_NUMBER, 'head_sha': HEAD,
             'version': 1, 'state': 'COMPLETED'}
    event = {'event_id': '6' * 32, 'source': 'REVIEWER', 'source_sha': HEAD,
             'version': 1, 'outcome': 'REVIEW_FAIL'}
    return advance_fixture.base_record(review_dispatch_claim=[claim],
                                       completion_events=[event])


class AdvanceGuidanceTests(unittest.TestCase):
    def run_both(self, entry_kwargs, *, guidance=GUIDANCE, patches=()):
        """(plan answer, advance answer) of the same inputs with the option."""
        answers = []
        for entry in (task_advance.plan_advance, task_advance.advance):
            with contextlib.ExitStack() as held:
                for item in patches:
                    held.enter_context(item())
                answers.append(entry(**dict(entry_kwargs, test_repair_guidance=guidance)))
        return answers

    def remote_kwargs(self, record, repair):
        store = _Store(record)
        return store, dict(task_id=record['task_id'], store=store, pr_number=PR_NUMBER,
                           cwd='/repo/task', repair_review_call=repair)

    def remote_patches(self, *extra):
        return (lambda: patch.object(task_advance, '_d6_snapshot',
                                     return_value=advance_fixture.d6()),
                lambda: patch.object(task_advance, '_pr_snapshot',
                                     return_value=advance_fixture.PR), *extra)

    def assert_guided(self, repair, failure_arg):
        repair.assert_called_once()
        kwargs = repair.call_args.kwargs
        self.assertEqual(kwargs['pm_guidance'], GUIDANCE)
        self.assertIsNotNone(kwargs[failure_arg])
        return kwargs

    def test_remote_test_repair_opens_with_the_guidance(self):
        repair = Mock(return_value={'state': 'DISPATCHED'})
        store, kwargs = self.remote_kwargs(_remote_fail_record(), repair)
        planned, result = self.run_both(kwargs, patches=self.remote_patches())
        self.assertEqual((planned['step'], planned['test_repair_guidance']),
                         ('REPAIR_REVIEW', {'kind': 'REMOTE_TEST', 'retry': False,
                                            'depends_on_completion_step': False}))
        self.assertEqual((result['step'], result['codes']), ('REPAIR_REVIEW', []))
        call = self.assert_guided(repair, 'remote_test_receipt')
        self.assertIsNone(call['retry_claim_id'])
        self.assertEqual(store.writes, [])

    def test_remote_test_repair_retry_carries_the_guidance(self):
        repair = Mock(return_value={'state': 'DISPATCHED'})
        record = _remote_fail_record(review_repair_claims=[_dispatched_test_claim()])
        _store, kwargs = self.remote_kwargs(record, repair)
        planned, result = self.run_both(kwargs, patches=self.remote_patches(
            lambda: patch.object(task_advance, 'derive_advance_repair_state',
                                 return_value='UNAVAILABLE')))
        self.assertEqual((planned['step'], planned['test_repair_guidance']),
                         ('REPAIR_RETRY', {'kind': 'REMOTE_TEST', 'retry': True,
                                           'depends_on_completion_step': False}))
        self.assertEqual(result['step'], 'REPAIR_RETRY')
        call = self.assert_guided(repair, 'remote_test_receipt')
        self.assertEqual(call['retry_claim_id'], '4' * 32)

    def test_required_check_repair_opens_with_the_guidance(self):
        reply = ({'total_count': 1, 'check_runs': [
            advance_fixture.check_run(conclusion='failure')]}, [{'filename': 'src/app.py'}])
        record = advance_fixture.base_record()
        store = _Store(record)
        repair = Mock(return_value={'repair': 'sent'})
        gh = lambda *_args: type('R', (), {'returncode': 0, 'stdout': '', 'stderr': ''})()
        kwargs = dict(task_id=record['task_id'], store=store, pr_number=PR_NUMBER,
                      github_get=advance_fixture.ci_github_get(reply, []),
                      dispatch_review_call=Mock(), repair_review_call=repair,
                      publish_gh_runner=gh, merge_gh_runner=gh)
        planned, result = self.run_both(kwargs, patches=(
            lambda: patch.object(task_advance, '_d6_snapshot',
                                 return_value=advance_fixture.d6()),
            lambda: patch.object(task_advance, '_review_outcomes', return_value=[]),
            # A policy with no CI re-run before repair.
            lambda: patch.object(repair_policy, 'ci_rerun_before_repair_max',
                                 return_value=0)))
        self.assertEqual((planned['step'], planned['test_repair_guidance']),
                         ('CI_FAILED', {'kind': 'REQUIRED_CHECK', 'retry': False,
                                        'depends_on_completion_step': False}))
        self.assertEqual((result['step'], result['codes']), ('CI_FAILED', []))
        call = self.assert_guided(repair, 'ci_failure')
        self.assertEqual(call['ci_failure']['check_run_id'], 1)
        kwargs['dispatch_review_call'].assert_not_called()
        self.assertEqual(store.writes, [])

    def completion_kwargs(self, record, repair, complete):
        store = _Store(record)
        runner = lambda _root, _args: type('R', (), {'returncode': 0, 'stdout': b''})()
        return store, dict(task_id=completion3494.ADV_TASK, store=store,
                           pr_number=drive3490.PR_NUMBER, github_get=drive3490._github_get,
                           run_task_complete_call=complete, repair_review_call=repair,
                           publish_git_runner=runner, publish_gh_runner=runner,
                           merge_gh_runner=runner, dispatch_review_call=Mock())

    def completion_patches(self, *extra):
        return (lambda: patch.object(task_advance, '_d6_snapshot',
                                     return_value=drive3490._d6()),
                lambda: patch.object(task_advance, '_review_outcomes', return_value=[]),
                lambda: patch.object(task_advance, '_pr_changed_test_modules',
                                     return_value=((), None)), *extra)

    def completion_record(self, claims=None):
        return completion3494.AdvanceRoutingTests.record(
            None, completion=completion3494._adv_completion(), claims=claims)

    def completing(self, store, completion):
        """A completion run that records completion on the Task, as the real one does."""
        def complete(_args, *, store):
            store.record['completion'] = copy.deepcopy(completion)
            return 1
        return Mock(side_effect=complete)

    def test_completion_run_failure_opens_its_repair_with_the_guidance(self):
        # No repair claim on the head: the plan cannot know the outcome; the real
        # step runs the completion tests, which fail, and opens the first repair.
        record = completion3494.AdvanceRoutingTests.record(None)
        repair = Mock(return_value={'state': 'DISPATCHED'})
        store, kwargs = self.completion_kwargs(record, repair, None)
        kwargs['run_task_complete_call'] = complete = self.completing(
            store, completion3494._adv_completion())
        planned, result = self.run_both(kwargs, patches=self.completion_patches())
        self.assertEqual((planned['step'], planned['codes']), ('RUN_TASK_COMPLETE', []))
        self.assertEqual(planned['test_repair_guidance'], {
            'kind': 'COMPLETION_TEST', 'retry': False, 'depends_on_completion_step': True,
            'note': task_advance.GUIDANCE_DEPENDS_NOTE})
        self.assertEqual((result['step'], result['codes']), ('REPAIR_REVIEW', []))
        self.assertEqual(result['test_repair_guidance'], {
            'kind': 'COMPLETION_TEST', 'used': True, 'completion_step_ran': True})
        call = self.assert_guided(repair, 'completion_test_failure')
        self.assertIsNone(call.get('retry_claim_id'))
        complete.assert_called_once()
        self.assertEqual(store.writes, [])

    def completion_outcome(self, completion, *, guidance, repair=None, capacity=None):
        """(advance answer, completion run, repair) of one completion run.

        A failed required check is the Mac check; capacity is the answer of the
        missing-machine check when it is not an ordinary failure.
        """
        record = completion3494.AdvanceRoutingTests.record(None)
        repair = repair or Mock(return_value={'state': 'DISPATCHED'})
        store, kwargs = self.completion_kwargs(record, repair, None)
        kwargs['run_task_complete_call'] = complete = self.completing(store, completion)
        if guidance is not None:
            kwargs['test_repair_guidance'] = guidance
        mac_run = dict(advance_fixture.check_run(conclusion='failure'),
                       name=task_advance._default_ci_profile().macos_check)
        with contextlib.ExitStack() as held:
            for item in self.completion_patches(
                    lambda: patch.object(task_advance, '_newest_check_run',
                                         return_value=mac_run),
                    lambda: patch.object(task_advance, '_mac_capacity_check',
                                         return_value=capacity or ('NOT_CAPACITY', None))):
                held.enter_context(item())
            result = task_advance.advance(**kwargs)
        self.assertEqual(store.writes, [])
        complete.assert_called_once()
        return result, repair

    CHECK_FAILED = {'state': 'BLOCKED', 'missing_gates': ['REQUIRED_CI_FAILED']}

    def test_completion_run_with_a_failed_check_opens_its_repair_with_the_guidance(self):
        plain, plain_repair = self.completion_outcome(self.CHECK_FAILED, guidance=None)
        result, repair = self.completion_outcome(self.CHECK_FAILED, guidance=GUIDANCE)
        self.assertEqual((plain['step'], plain['codes']), ('CI_FAILED', []))
        self.assertNotIn('pm_guidance', plain_repair.call_args.kwargs)
        self.assertEqual(result, dict(plain, test_repair_guidance={
            'kind': 'REQUIRED_CHECK', 'used': True, 'completion_step_ran': True}))
        call = self.assert_guided(repair, 'ci_failure')
        self.assertIsNone(call['retry_claim_id'])

    def test_completion_run_with_no_test_repair_says_the_guidance_was_not_used(self):
        refusal = task_advance.LLMToolError('refused')
        refusal.review_repair_code = 'REPAIR_LIMIT_REACHED'
        rerun = ('RERUN_PENDING', ('WAITING_CI', ['MAC_CI_RERUN_PENDING'], None))
        passed = {'state': 'PM_EVIDENCE_READY', 'missing_gates': []}
        for label, outcome, options, calls in (
                ('completion passes', passed, {}, 0),
                ('machine missing, the check is run again', self.CHECK_FAILED,
                 {'capacity': rerun}, 0),
                ('the repair call refuses before a claim', self.CHECK_FAILED,
                 {'repair': Mock(side_effect=refusal)}, 1)):
            with self.subTest(label):
                plain, _repair = self.completion_outcome(outcome, guidance=None, **options)
                if 'repair' in options:
                    options['repair'].reset_mock()
                result, repair = self.completion_outcome(outcome, guidance=GUIDANCE, **options)
                # Run, recorded and routed as without the option; only the
                # statement that the text was not used is added.
                self.assertEqual(result, dict(
                    plain, codes=[*plain['codes'], REFUSED], test_repair_guidance={
                        'kind': 'COMPLETION_TEST', 'used': False, 'completion_step_ran': True,
                        'note': task_advance.GUIDANCE_NOT_USED_NOTE}))
                self.assertEqual(repair.call_count, calls)

    def test_completion_test_repair_retry_carries_the_guidance(self):
        answered = completion3494._adv_identity(
            completion3494.ADV_HEAD, [(completion3494.FAIL_PATH, completion3494.OUT1)])
        record = self.completion_record([completion3494._adv_claim(
            completion3494.ADV_HEAD, answered)])
        complete, repair = Mock(return_value=1), Mock(return_value={'state': 'DISPATCHED'})
        store, kwargs = self.completion_kwargs(record, repair, complete)
        planned, result = self.run_both(kwargs, patches=self.completion_patches(
            lambda: patch.object(task_advance, 'derive_advance_repair_state',
                                 return_value='UNAVAILABLE')))
        self.assertEqual((planned['step'], planned['test_repair_guidance']),
                         ('RUN_TASK_COMPLETE', {'kind': 'COMPLETION_TEST', 'retry': True,
                                                'depends_on_completion_step': False}))
        self.assertEqual((result['step'], result['codes']), ('REPAIR_REVIEW', []))
        call = self.assert_guided(repair, 'completion_test_failure')
        self.assertEqual(call['retry_claim_id'], f'{1:032x}')
        complete.assert_not_called()
        self.assertEqual(store.writes, [])

    def test_any_other_step_refuses_before_any_write_and_takes_no_step(self):
        refused = {'step': 'REFUSED', 'result': None, 'next': 'REFUSED',
                   'codes': [REFUSED], 'acked': []}

        def review_repair_case():
            repair = Mock(return_value={'state': 'DISPATCHED'})
            store, kwargs = self.remote_kwargs(_review_fail_record(), repair)
            return store, kwargs, self.remote_patches(
                lambda: patch.object(task_advance, '_review_outcomes', return_value=[])), \
                [repair]

        def review_dispatch_case():
            record = advance_fixture.base_record()
            store, dispatch = _Store(record), Mock(return_value={})
            kwargs = dict(task_id=record['task_id'], store=store, pr_number=PR_NUMBER,
                          github_get=lambda path: advance_fixture.green_linux_ci(path),
                          dispatch_review_call=dispatch, repair_review_call=Mock())
            return store, kwargs, (
                lambda: patch.object(task_advance, '_d6_snapshot',
                                     return_value=advance_fixture.d6()),
                lambda: patch.object(task_advance, '_review_outcomes', return_value=[])), \
                [dispatch, kwargs['repair_review_call']]

        def ci_rerun_case():
            # The run names its workflow run, so a re-run is asked before a repair
            # and recorded first (record_completion_event).
            run = dict(advance_fixture.check_run(conclusion='failure'),
                       details_url='https://example.test/actions/runs/8/job/9')
            reply = ({'total_count': 1, 'check_runs': [run]}, [{'filename': 'src/app.py'}])
            record = advance_fixture.base_record()
            store, rerun, repair = _Store(record), Mock(), Mock()
            kwargs = dict(task_id=record['task_id'], store=store, pr_number=PR_NUMBER,
                          github_get=advance_fixture.ci_github_get(reply, []),
                          dispatch_review_call=Mock(), repair_review_call=repair,
                          ci_rerun_call=rerun)
            return store, kwargs, (
                lambda: patch.object(task_advance, '_d6_snapshot',
                                     return_value=advance_fixture.d6()),
                lambda: patch.object(task_advance, '_review_outcomes', return_value=[]),
                lambda: patch.object(repair_policy, 'ci_rerun_before_repair_max',
                                     return_value=1)), [rerun, repair]

        def completion_hold_case():
            # The stored completion failure has a repair claim on the head whose
            # repair is still running: the step waits and opens no test repair.
            answered = completion3494._adv_identity(
                completion3494.ADV_HEAD, [(completion3494.FAIL_PATH, completion3494.OUT1)])
            record = self.completion_record([completion3494._adv_claim(
                completion3494.ADV_HEAD, answered)])
            complete, repair = Mock(return_value=1), Mock()
            store, kwargs = self.completion_kwargs(record, repair, complete)
            return store, kwargs, self.completion_patches(
                lambda: patch.object(task_advance, 'derive_advance_repair_state',
                                     return_value='RUNNING')), [complete, repair]

        for label, case, step in (('review repair', review_repair_case, 'REPAIR_REVIEW'),
                                  ('review dispatch', review_dispatch_case, 'DISPATCH_REVIEW'),
                                  ('ci re-run before repair', ci_rerun_case, 'WAITING_CI'),
                                  ('completion repair still running',
                                   completion_hold_case, 'RUN_TASK_COMPLETE')):
            with self.subTest(label):
                store, kwargs, patches, calls = case()
                with contextlib.ExitStack() as held:
                    for item in patches:
                        held.enter_context(item())
                    # Without the option the plan names this step.
                    self.assertEqual(task_advance.plan_advance(**kwargs)['step'], step)
                planned, result = self.run_both(kwargs, patches=patches)
                self.assertEqual(result, dict(refused, task_id=kwargs['task_id']))
                self.assertEqual(planned, {'task_id': kwargs['task_id'], 'plan': True,
                                           'advisory': True, 'step': 'REFUSED',
                                           'codes': [REFUSED]})
                for called in calls:
                    called.assert_not_called()
                self.assertEqual(store.writes, [])

        with self.subTest('the review repair fixture repairs without the option'):
            store, kwargs, patches, (repair,) = review_repair_case()
            with contextlib.ExitStack() as held:
                for item in patches:
                    held.enter_context(item())
                result = task_advance.advance(**kwargs)
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            repair.assert_called_once()
            self.assertNotIn('pm_guidance', repair.call_args.kwargs)
            for name in ('remote_test_receipt', 'ci_failure', 'completion_test_failure'):
                self.assertIsNone(repair.call_args.kwargs.get(name))

    def test_guidance_the_repair_function_refuses_is_refused_the_same_way(self):
        cases = {'empty': ('  \n', 'REPAIR_GUIDANCE_EMPTY'),
                 'over long': ('a' * (review_repair.PM_GUIDANCE_MAX_CHARS + 1),
                               'REPAIR_GUIDANCE_TOO_LARGE'),
                 'not text': (7, 'REPAIR_GUIDANCE_INVALID')}
        for label, (text, code) in cases.items():
            with self.subTest(label):
                repair = Mock()
                store, kwargs = self.remote_kwargs(_remote_fail_record(), repair)
                snapshot = Mock(side_effect=AssertionError('no step is decided'))
                planned, result = self.run_both(kwargs, guidance=text, patches=(
                    lambda: patch.object(task_advance, '_d6_snapshot', snapshot),))
                self.assertEqual((result['step'], result['codes']), ('REFUSED', [code]))
                self.assertEqual((planned['step'], planned['codes']), ('REFUSED', [code]))
                repair.assert_not_called()
                snapshot.assert_not_called()
                self.assertEqual(store.writes, [])


class GuidanceReachesClaimAndPacketTests(unittest.TestCase):
    """The text advance passes is bound to the new claim and sent in the packet."""

    def setUp(self):
        worker_policy_fixture.install(self)

    def test_claim_digest_and_packet_text(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = TempTaskStore(temp.name, dict(_record(), pm_session_id='pm-session-1'))
        sent, delivered = [], []

        def record(**request):
            return store.put({'task_id': request['repair_task_id']})

        def adapter(**request):
            sent.append(request)
            return {'status': 'DISPATCHED', 'head': REPAIR_HEAD}

        call = task_advance._with_test_repair_guidance(
            review_repair.repair_review, GUIDANCE, delivered)
        call(store=store, task_id=REPAIR_TASK, executor_task=EXECUTOR, pr_number=REPAIR_PR,
             remote_test_receipt=_receipt(), current_head=lambda *_: REPAIR_HEAD,
             repair_task_recorder=record, dispatch_adapter=adapter, auto=True)
        claim, = store.get(REPAIR_TASK)['review_repair_claims']
        self.assertEqual(claim['pm_guidance']['sha256'],
                         hashlib.sha256(GUIDANCE.encode('utf-8')).hexdigest())
        self.assertEqual(sent[0]['packet']['pm_guidance'], GUIDANCE)
        self.assertEqual(delivered, ['REMOTE_TEST'])


class CommandOptionTests(unittest.TestCase):
    def run_cli(self, argv):
        args = parser_for_cli().parse_args(['task', 'advance', '1' * 32] + argv)
        store = type('Store', (), {'get': lambda self, _task_id: {}})()
        answer = {'task_id': '1' * 32, 'step': 'REFUSED', 'codes': [REFUSED]}
        with patch('llmtool.task_advance.advance', return_value=answer) as advance, \
                patch('llmtool.task_advance.plan_advance', return_value=answer) as plan, \
                patch('llmtool.pm_caller.check_caller'), \
                patch.object(task_submission_cli, '_pending_split_refusal', return_value=None), \
                patch.object(task_submission_cli, '_repair_root_task_refusal',
                             return_value=None), \
                patch.object(task_submission_cli, '_enter_driver_lock', return_value=None), \
                patch.object(task_submission_cli, '_attach_advance_no_change_reply'), \
                redirect_stdout(io.StringIO()):
            task_submission_cli.run_task_advance(args, store=store)
        return advance, plan

    def test_the_option_reaches_advance_and_plan_only_when_given(self):
        advance, _plan = self.run_cli(['--test-repair-guidance', GUIDANCE])
        self.assertEqual(advance.call_args.kwargs['test_repair_guidance'], GUIDANCE)
        _advance, plan = self.run_cli(['--plan', '--test-repair-guidance', GUIDANCE])
        self.assertEqual(plan.call_args.kwargs['test_repair_guidance'], GUIDANCE)
        advance, _plan = self.run_cli([])
        self.assertNotIn('test_repair_guidance', advance.call_args.kwargs)


if __name__ == '__main__':
    unittest.main()
