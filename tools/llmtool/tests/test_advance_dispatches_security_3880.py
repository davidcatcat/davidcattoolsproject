"""#3880: task advance dispatches the required security review itself.

PRs 3873, 3874 and 3875 on 2026-12-08: the head needed a security review and
had none, so the formal review dispatch was refused SECURITY_REVIEW_REQUIRED
(the #3628 gate) and task advance stopped after one step; the PM then
dispatched the security review by hand (``task review --version 9N``).

Every id and head is a placeholder. GitHub reads are injected, the Task store
lives in a temporary directory, and the dispatch_review entry point is
replaced by a recorder, so no Reviewer or Developer is started.
"""

import contextlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import review_classify, review_dispatch, review_result, task_advance, task_store
from llmtool.errors import LLMToolError
import worker_policy_fixture

try:
    from tests.test_advance_records_security_fix_3842 import (  # noqa: F401
        D6, EXECUTOR, HEAD, PR, PR_SNAPSHOT, TASK, _AdvanceStore, _make_task_record,
        _reviewer_events, _seed, setUpModule, tearDownModule)
except ImportError:
    from test_advance_records_security_fix_3842 import (  # noqa: F401
        D6, EXECUTOR, HEAD, PR, PR_SNAPSHOT, TASK, _AdvanceStore, _make_task_record,
        _reviewer_events, _seed, setUpModule, tearDownModule)


NOT_PASS = task_advance.REVIEW_SECURITY_NOT_PASS
RULE_FILE = [{'filename': 'AGENTS.md', 'status': 'modified'}]
PLAIN_FILE = [{'filename': 'docs/guide.md', 'status': 'modified'}]
# The keywords `task review` (run_task_review_dispatch) passes besides its
# optional explicit Reviewer, which defaults to None.
MANUAL_DISPATCH_KEYWORDS = {'store', 'task_id', 'executor_task', 'pr_number', 'version'}


def _github(files, reads):
    """Exact-head GitHub reads for this PR; anything else is a test error."""
    def get(path):
        reads.append(path)
        if path == f'pulls/{PR}':
            return {'number': PR, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False}
        if path == f'pulls/{PR}/files?per_page=100':
            return [dict(item) for item in files]
        if path.startswith(f'issues/{PR}/comments'):
            return []
        raise AssertionError(f'unexpected read: {path}')
    return get


class _Dispatch:
    """Stands in for review_dispatch.dispatch_review; it records every call."""

    def __init__(self, refusal=None):
        self.calls = []
        self.refusal = refusal

    def __call__(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.refusal is not None:
            error = LLMToolError(f'{self.refusal}: placeholder refusal')
            error.review_dispatch_code = self.refusal
            raise error
        return {'state': 'DISPATCHED', 'pr': kwargs['pr_number'], 'head_sha': HEAD,
                'version': kwargs['version']}


def _patches(dispatch, *, sensitive=None):
    """The advance inputs that are not under test; the head is ready for review."""
    stack = contextlib.ExitStack()
    for name, value in (('_d6_snapshot', dict(D6)),
                        ('_pr_snapshot', dict(PR_SNAPSHOT)),
                        ('_review_outcomes', []),
                        ('_pr_docs_only', False),
                        ('_pinned_test_modules', ((), None)),
                        ('_review_ci_gate', (None, None)),
                        ('_pr_changed_test_modules', ((), None)),
                        ('_pre_review_action', 'DISPATCH_REVIEW')):
        stack.enter_context(mock.patch.object(task_advance, name, return_value=value))
    # The one entry point the manual security dispatch also calls.
    stack.enter_context(mock.patch.object(review_dispatch, 'dispatch_review', dispatch))
    if sensitive is not None:
        stack.enter_context(mock.patch.object(
            review_result.sensitive_paths, 'is_sensitive', return_value=sensitive))
    return stack


class AdvanceDispatchesSecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.policy_path = worker_policy_fixture.install(self)
        self.real = task_store.TaskStore(Path(self.temp.name).resolve() / 'tasks')
        self.store = _AdvanceStore(self.real)
        self.repairs = []
        self.reads = []

    def _create(self):
        return self.real.create(_make_task_record(profile='agy'))

    def _advance(self, dispatch, files=RULE_FILE, **patch_options):
        def repair(**kwargs):
            self.repairs.append(kwargs)
            return {'attempt': 1, 'repair_task_id': 'repair-placeholder'}

        with _patches(dispatch, **patch_options):
            return task_advance.advance(
                task_id=TASK, store=self.store, pr_number=PR,
                github_get=_github(files, self.reads), repair_review_call=repair)

    def _plan(self, dispatch, files=RULE_FILE, **patch_options):
        with _patches(dispatch, **patch_options):
            return task_advance.plan_advance(
                task_id=TASK, store=self.store, pr_number=PR,
                github_get=_github(files, self.reads))

    # A1: a head that needs a security review and has none gets one.

    def test_required_security_review_is_dispatched_through_the_manual_entry_point(self):
        self._create()
        dispatch = _Dispatch()
        result = self._advance(dispatch)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW', result)
        self.assertEqual(result['codes'], [])
        self.assertEqual(result['review_kind'], 'security')
        self.assertEqual(result['security_review_version'], 91)
        self.assertEqual(len(dispatch.calls), 1)
        call = dispatch.calls[0]
        # The manual call's keywords: no explicit Reviewer (dispatch_review selects
        # the security Reviewer and applies its gates and quota), no formal fallback.
        self.assertEqual(set(call), MANUAL_DISPATCH_KEYWORDS)
        self.assertEqual((call['task_id'], call['executor_task'], call['pr_number']),
                         (TASK, EXECUTOR, PR))
        self.assertEqual(call['version'], 91)
        # dispatch_review derives the security kind from this version.
        self.assertEqual(review_classify.classify_version_space(
            {'review_kind': 'formal', 'version': call['version']}), 'security')
        self.assertIn(f'pulls/{PR}/files?per_page=100', self.reads)

    def test_plan_names_the_security_dispatch_and_dispatches_nothing(self):
        self._create()
        dispatch = _Dispatch()
        planned = self._plan(dispatch)
        self.assertEqual(planned['step'], 'DISPATCH_REVIEW', planned)
        self.assertEqual(planned['codes'], [])
        self.assertEqual(planned['review_kind'], 'security')
        self.assertEqual(planned['security_review_version'], 91)
        self.assertEqual(dispatch.calls, [])
        self.assertEqual(self.real.get(TASK).get('review_dispatch_claim', []), [])

    def test_security_version_is_above_every_stored_version(self):
        def record(*versions):
            return {'review_dispatch_claim': [
                {'pr': PR, 'head_sha': HEAD, 'version': version} for version in versions]}

        self.assertEqual(task_advance._security_dispatch_version(record()), 91)
        self.assertEqual(task_advance._security_dispatch_version(record(1, 2)), 91)
        self.assertEqual(task_advance._security_dispatch_version(record(1, 91)), 92)
        self.assertEqual(task_advance._security_dispatch_version(record(3, 93, 92)), 94)

    # A2: after a security PASS at the head the next advance dispatches the formal review.

    def test_security_pass_at_head_dispatches_the_formal_review(self):
        _seed(self.real, verdict='PASS')
        dispatch = _Dispatch()
        result = self._advance(dispatch)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW', result)
        self.assertNotIn('review_kind', result)
        self.assertEqual(len(dispatch.calls), 1)
        self.assertEqual(dispatch.calls[0]['version'], 1)
        self.assertEqual(review_classify.classify_version_space(
            {'review_kind': 'formal', 'version': 1}), 'formal')

    # A3: a running or unrecorded security review at the head starts nothing new.

    def test_running_security_review_dispatches_nothing_new(self):
        # The store moves a security claim from CLAIMED only to UNKNOWN or
        # COMPLETED, so CLAIMED is the running state. It keeps the existing
        # #3628/#3842 stop (pinned by test_advance_records_security_fix_3842).
        _seed(self.real, state='CLAIMED')
        claims_before = self.real.get(TASK)['review_dispatch_claim']
        dispatch = _Dispatch()
        result = self._advance(dispatch)
        self.assertEqual(result['step'], NOT_PASS, result)
        self.assertEqual(result['codes'][0], NOT_PASS)
        self.assertNotIn('review_kind', result)
        self.assertEqual(dispatch.calls, [])
        self.assertEqual(self.repairs, [])
        self.assertEqual(self.real.get(TASK)['review_dispatch_claim'], claims_before)
        self.assertEqual(self._plan(dispatch)['step'], NOT_PASS)
        self.assertEqual(dispatch.calls, [])

    def test_unrecorded_security_result_dispatches_nothing_new(self):
        # Security v91 F1: a security claim at the head whose result is not
        # recorded (UNKNOWN: the dispatch lost its process, or stopped on a
        # quota limit) is not a PASS, so advance reports the waiting step and
        # starts no new security or formal review.
        for extra in ({}, {'unknown_reason': 'QUOTA_OR_USAGE_LIMIT'}):
            with self.subTest(extra=extra):
                temp = tempfile.TemporaryDirectory()
                self.addCleanup(temp.cleanup)
                self.real = task_store.TaskStore(Path(temp.name).resolve() / 'tasks')
                self.store = _AdvanceStore(self.real)
                self.repairs = []
                record = _seed(self.real, state='CLAIMED')
                claimed = record['review_dispatch_claim'][0]
                # The store moves a CLAIMED claim on to UNKNOWN (no session, no result).
                self.real.compare_and_update(
                    TASK, expected={'record_sha256': record['record_sha256']},
                    review_dispatch_claim=[dict(claimed, state='UNKNOWN', **extra)])
                claims_before = self.real.get(TASK)['review_dispatch_claim']
                self.assertEqual(claims_before[0]['state'], 'UNKNOWN')
                self.assertNotIn('review_result', claims_before[0])
                dispatch = _Dispatch()
                result = self._advance(dispatch)
                self.assertEqual(result['step'], NOT_PASS, result)
                self.assertEqual(result['codes'][0], NOT_PASS)
                self.assertNotIn('review_kind', result)
                self.assertNotIn('security_review_version', result)
                self.assertEqual(dispatch.calls, [])
                self.assertEqual(self.repairs, [])
                self.assertEqual(self.real.get(TASK)['review_dispatch_claim'], claims_before)
                planned = self._plan(dispatch)
                self.assertEqual(planned['step'], NOT_PASS)
                self.assertNotIn('review_kind', planned)
                self.assertEqual(dispatch.calls, [])

    # A4: a security FAIL at the head is recorded for the PM's security repair
    # (#4045: the recording call starts no repair; `task repair` does).

    def test_security_fail_at_head_is_recorded_for_the_security_repair(self):
        _seed(self.real, verdict='FIX')
        dispatch = _Dispatch()
        result = self._advance(dispatch)
        self.assertEqual(result['step'], 'RECORD_REVIEW_RESULT', result)
        self.assertEqual(result['security_review_result']['state'], 'REVIEW_FAIL')
        self.assertNotIn('review_kind', result)
        self.assertEqual(dispatch.calls, [])
        self.assertEqual(self.repairs, [])
        self.assertEqual(len(_reviewer_events(self.real)), 1)

    # A5: a head that needs no security review keeps its formal dispatch.

    def test_head_without_security_need_keeps_the_formal_dispatch(self):
        self._create()
        dispatch = _Dispatch()
        result = self._advance(dispatch, files=PLAIN_FILE, sensitive=False)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW', result)
        self.assertNotIn('review_kind', result)
        self.assertNotIn('security_review_version', result)
        self.assertEqual(len(dispatch.calls), 1)
        self.assertEqual(dispatch.calls[0]['version'], 1)
        planned = self._plan(_Dispatch(), files=PLAIN_FILE, sensitive=False)
        self.assertEqual(planned['step'], 'DISPATCH_REVIEW')
        self.assertNotIn('review_kind', planned)

    def test_unknown_security_need_keeps_the_formal_dispatch(self):
        # security_required cannot tell (the PR cannot be read): the formal
        # dispatch runs as before, so its own gate keeps its own refusal.
        self._create()
        dispatch = _Dispatch()
        reads = []

        def pr_unreadable(path):
            reads.append(path)
            if path.startswith(f'issues/{PR}/comments'):
                return []
            raise OSError('placeholder read failure')

        with _patches(dispatch):
            result = task_advance.advance(
                task_id=TASK, store=self.store, pr_number=PR, github_get=pr_unreadable,
                repair_review_call=lambda **_kwargs: None)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW', result)
        self.assertNotIn('review_kind', result)
        self.assertEqual(len(dispatch.calls), 1)
        self.assertEqual(dispatch.calls[0]['version'], 1)
        self.assertIn(f'pulls/{PR}', reads)

    # A6: every refusal of the security dispatch reaches the result under its own code.

    def test_security_dispatch_refusal_keeps_its_own_code(self):
        self._create()
        for code in ('SECURITY_REVIEWER_SAME_FAMILY', 'REVIEWER_NOT_ALLOWED'):
            with self.subTest(code=code):
                dispatch = _Dispatch(refusal=code)
                result = self._advance(dispatch)
                self.assertEqual(result['step'], 'DISPATCH_REVIEW', result)
                self.assertEqual(result['codes'], [code])
                self.assertEqual(result['review_kind'], 'security')
                # One attempt only: no formal Reviewer fallback replaces it.
                self.assertEqual(len(dispatch.calls), 1)
                self.assertEqual(dispatch.calls[0]['version'], 91)
                self.assertEqual(
                    self.real.get(TASK).get('review_dispatch_claim', []), [])


class PlanAnswerReadsNoReviewKindTests(unittest.TestCase):
    # A8: the #2680 guard. plan_advance.answer names the security review from
    # security_review_version and the module constant; it reads no claim kind,
    # version or verdict directly, so it is not a new reader.

    def test_plan_answer_is_not_a_direct_review_reader(self):
        try:
            from tests.test_review_classify_guard_2680 import scan_source
        except ImportError:
            from test_review_classify_guard_2680 import scan_source
        source = Path(task_advance.__file__).read_text(encoding='utf-8')
        found = scan_source(source, task_advance.__file__)
        self.assertNotIn('plan_advance.answer', found)
        self.assertNotIn('plan_advance', found)

    def test_plan_answer_keeps_a_result_without_security_version_formal(self):
        result = {'step': 'DISPATCH_REVIEW', 'codes': [], 'review_kind': 'security'}
        with mock.patch.object(task_advance, '_advance_step', return_value=result):
            planned = task_advance.plan_advance(task_id=TASK, store=object())
        self.assertEqual(planned['step'], 'DISPATCH_REVIEW')
        self.assertNotIn('review_kind', planned)
        self.assertNotIn('security_review_version', planned)

    def test_plan_answer_names_the_security_version_it_is_given(self):
        result = {'step': 'DISPATCH_REVIEW', 'codes': [],
                  'review_kind': 'security', 'security_review_version': 92}
        with mock.patch.object(task_advance, '_advance_step', return_value=result):
            planned = task_advance.plan_advance(task_id=TASK, store=object())
        self.assertEqual(planned['review_kind'], 'security')
        self.assertEqual(planned['security_review_version'], 92)


if __name__ == '__main__':
    unittest.main()
