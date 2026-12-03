"""#3270 part 2: a COMPLETED formal claim whose stored result cannot be recorded stops advance.

Every claim, record and comment here is synthetic, and every provider, GitHub and
poster call is a fake: no Reviewer process, network or real GitHub call happens.
The sensitive screen is never involved, so nothing here mocks or weakens it.
"""

import copy
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import active_pm_inbox, merge_train_store, review_dispatch, task_advance, task_drive
from llmtool.errors import LLMToolError

import test_codex_verdict_post_2769 as post_tests
import test_task_advance_plan as plan_tests


HEAD, TASK, STAMP = post_tests.HEAD, post_tests.TASK, post_tests.STAMP
STOP_CODE = 'COMPLETED_REVIEW_RESULT_UNRECORDABLE'
STOP_STEP = 'REVIEW_UNUSABLE_STOPPED'
RANGE_CODE = 'REVIEW_VERSION_RANGE_EXHAUSTED'

_code_tree_patch = None
_fast_forward_patch = None


def setUpModule():
    # Same stubs as the #3253 tests: advance must not read a live checkout.
    global _code_tree_patch, _fast_forward_patch
    _code_tree_patch = patch('llmtool.source_freshness.code_tree', return_value='d' * 64)
    _code_tree_patch.start()
    _fast_forward_patch = patch('llmtool.task_advance._fast_forward_installed_checkout',
                                return_value=None)
    _fast_forward_patch.start()


def tearDownModule():
    _code_tree_patch.stop()
    _fast_forward_patch.stop()


def claude_text(verdict='FAIL', version=1):
    """A synthetic non-structured verdict text for a Codex-family Task (generic path)."""
    marker = 'PASS' if verdict == 'PASS' else 'FIX'
    return '\n'.join((
        f'<!-- activity: type=review_verdict actor=Claude target=PM status={marker} -->',
        f'Verdict: {verdict} | Version: v{version} | HEAD: {HEAD}',
        'Finding: the retry count is lost.'))


def generic_claim(version=1, *, verdict='FAIL', text=None, **result_changes):
    """A COMPLETED claim whose text carries no Codex or AGY marker (generic path)."""
    claim = post_tests.codex_claim(
        verdict, version=version,
        text=claude_text(verdict, version) if text is None else text)
    claim['review_result'].update(result_changes)
    return claim


def codex_claim(verdict='PASS', *, version=1, **result_changes):
    """A COMPLETED claim with a structured Codex text (post, then record)."""
    claim = post_tests.codex_claim(verdict, version=version)
    claim['review_result'].update(result_changes)
    return claim


def record_of(*claims, profile='codex'):
    record = post_tests.rec(claims[0])
    record['review_dispatch_claim'] = list(claims)
    record['developer']['provider_profile'] = profile
    return record


def other_claim(version, state):
    """Another attempt on the same head, in a given state."""
    claim = post_tests.codex_claim('FAIL', version=version)
    claim['state'] = state
    return claim


class _Store(plan_tests.Store):
    def __init__(self, record, calls, root):
        super().__init__(record, calls)
        self.root = root


class _Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.runs = 0

    def fresh_root(self):
        """A new store root per run: the verdict-post receipt sits beside it.

        The receipt is keyed by Task and reviewer and holds a digest of the
        posted text, so a run that posts a different text must not see the
        receipt of an earlier run or sub-test.
        """
        self.runs += 1
        base = Path(self.temp.name) / f'run-{self.runs}'
        base.mkdir()
        root = base / 'tasks'
        root.mkdir()
        return root

    def run_one(self, entry, record, *, record_call=None, comments=()):
        """Run plan_advance or advance on a copy of record; return (result, ctx)."""
        calls, posted, dispatched = [], [], []
        store = _Store(copy.deepcopy(record), calls, self.fresh_root())
        base_get = plan_tests.github()

        def github_get(path):
            if path.startswith('issues/') and 'comments' in path:
                return copy.deepcopy(list(comments))
            return base_get(path)

        def poster(_root, _pr, body):
            posted.append(body)
            return post_tests.posted(321, body)

        def dispatch(**kwargs):
            dispatched.append(kwargs)
            return {'state': 'DISPATCHED'}

        options = {} if record_call is None else {'record_review_result_call': record_call}
        with patch.object(task_advance, '_d6_snapshot',
                          side_effect=lambda *_a, **_k: dict(plan_tests.d6())), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(review_dispatch, '_policy',
                          return_value=SimpleNamespace(allowed=True)), \
             patch.object(review_dispatch, '_resolve_github_login',
                          return_value=post_tests.LOGIN), \
             patch.object(review_dispatch, '_create_issue_comment', side_effect=poster), \
             patch.object(merge_train_store, 'find_by_pr', return_value=None), \
             patch.object(active_pm_inbox, 'ack',
                          side_effect=lambda *_a, **_k: calls.append('ack')), \
             redirect_stdout(io.StringIO()):
            result = entry(task_id=TASK, store=store, pr_number=17, cwd='/repo/task',
                           github_get=github_get, dispatch_review_call=dispatch, **options)
        return result, SimpleNamespace(calls=calls, posted=posted, dispatched=dispatched,
                                       store=store)

    def assert_nothing_written(self, ctx, record):
        self.assertNotIn('store.record_completion_event', ctx.calls)
        self.assertNotIn('store.compare_and_update', ctx.calls)
        self.assertEqual(ctx.dispatched, [])
        self.assertEqual(ctx.store.record, record)

    def assert_named_stop(self, result, *, after, version=None, codes=None, next_action=None):
        """The stop: fixed step and code, next-version naming, nothing dispatched."""
        version = after + 1 if version is None else version
        self.assertEqual(result['step'], STOP_STEP)
        self.assertEqual(result['codes'], [STOP_CODE] if codes is None else codes)
        self.assertEqual(result['next'], f'DISPATCH_REVIEW version={version}'
                         if next_action is None else next_action)
        self.assertEqual(result['result'], {
            'pr': 17, 'head_sha': HEAD, 'after_version': after, 'version': version})

    def stop_both(self, record, *, after, **expected):
        """Real advance and plan reach the same stop for the same record."""
        real, ctx = self.run_one(task_advance.advance, record)
        self.assert_named_stop(real, after=after, **expected)
        self.assert_nothing_written(ctx, record)
        planned, plan_ctx = self.run_one(task_advance.plan_advance, record)
        self.assertEqual(planned['step'], real['step'])
        self.assertEqual(planned['codes'], real['codes'])
        self.assertEqual(planned['next'], real['next'])
        self.assertIs(planned['plan'], True)
        self.assertEqual(plan_ctx.posted, [])
        self.assert_nothing_written(plan_ctx, record)
        return real, ctx


class StoredResultStopTests(_Base):
    """Acceptance 1 to 3: the claim's own stored result cannot be recorded."""

    def test_wrong_stored_task_run_contract_or_head_stops(self):
        for key, value in (('task_id', 'f' * 32), ('run_id', 'e' * 32),
                           ('contract_digest', 'c' * 64), ('head', 'b' * 40)):
            with self.subTest(key=key):
                record = record_of(generic_claim(**{key: value}))
                self.stop_both(record, after=1)

    def test_text_that_is_not_a_verdict_stops(self):
        for text in ('This review has no verdict header at all.',
                     'one line only',
                     claude_text('FAIL', 2),                  # another version
                     claude_text('FAIL').replace(HEAD, 'b' * 40)):  # another head
            with self.subTest(text=text[:30]):
                record = record_of(generic_claim(text=text))
                self.stop_both(record, after=1)

    def test_pass_fail_mismatch_stops_on_the_generic_path(self):
        # A stored PASS over a FAIL text. (A non-formal "PASS" text classifies as
        # FAIL, so the other direction needs the structured Codex text below.)
        record = record_of(generic_claim(verdict='PASS', text=claude_text('FAIL')))
        self.stop_both(record, after=1)

    def test_codex_claim_is_posted_then_stops_on_a_pass_fail_mismatch(self):
        # The #2769 post comes first and is unchanged; then recording refuses.
        for stored, text_verdict in (('FAIL', 'PASS'), ('PASS', 'FAIL')):
            with self.subTest(stored=stored, text=text_verdict):
                claim = post_tests.codex_claim(stored)
                claim['review_result']['review_text'] = post_tests.codex_text(text_verdict)
                record = record_of(claim, profile='claude')
                real, ctx = self.run_one(task_advance.advance, record)
                self.assert_named_stop(real, after=1)
                self.assertEqual(ctx.posted, [post_tests.codex_text(text_verdict)])
                self.assert_nothing_written(ctx, record)
                planned, plan_ctx = self.run_one(task_advance.plan_advance, record)
                self.assertEqual((planned['step'], planned['codes'], planned['next']),
                                 (real['step'], real['codes'], real['next']))
                self.assertEqual(plan_ctx.posted, [])

    def test_codex_claim_whose_post_refuses_first_keeps_its_handling(self):
        # A wrong stored head is refused by the post binding check, not by the
        # record step, so it is not this stop in the real run or in the plan.
        record = record_of(codex_claim('PASS', head='b' * 40), profile='claude')
        real, ctx = self.run_one(task_advance.advance, record)
        self.assertEqual(real['step'], 'REVIEW_NOT_POSTED')
        self.assertNotIn(STOP_CODE, real['codes'])
        self.assertEqual(ctx.posted, [])
        planned, _ = self.run_one(task_advance.plan_advance, record)
        self.assertEqual(planned['step'], 'RECORD_REVIEW_RESULT')
        self.assertNotIn('next', planned)

    def test_stop_is_one_drive_already_returns_on_the_first_time(self):
        record = record_of(generic_claim(head='b' * 40))
        calls = []

        def one_advance(**_kwargs):
            calls.append(1)
            return self.run_one(task_advance.advance, record)[0]

        driven = task_drive.drive(
            task_id=TASK, max_steps=5, advance_call=one_advance,
            code_tree_read=lambda: 'd' * 64,
            sleep=lambda _seconds: self.fail('drive must not poll'))
        self.assertEqual(len(calls), 1)
        self.assertEqual(driven['step'], STOP_STEP)
        self.assertEqual(driven['codes'], [STOP_CODE])
        self.assertEqual(driven['next'], 'DISPATCH_REVIEW version=2')

    def test_stop_never_adds_the_refusal_code_or_a_claim(self):
        record = record_of(generic_claim(head='b' * 40))
        real, ctx = self.run_one(task_advance.advance, record)
        self.assertNotIn('REVIEW_RESULT_INVALID', real['codes'])
        self.assertEqual(len(ctx.store.record['review_dispatch_claim']), 1)


class NextVersionNamingTests(_Base):
    """Acceptance 2: the #3253 naming, range stop and live-attempt hold."""

    def test_next_version_is_above_every_claim_on_the_pr(self):
        ended = other_claim(1, 'COMPLETED')
        bad = generic_claim(2, head='b' * 40)
        self.stop_both(record_of(ended, bad), after=2, version=3)

    def test_live_attempt_on_the_head_holds_the_naming(self):
        for state in ('CLAIMED', 'DISPATCHED'):
            with self.subTest(state=state):
                live = other_claim(1, state)
                bad = generic_claim(2, head='b' * 40)
                record = record_of(live, bad)
                real, ctx = self.run_one(task_advance.advance, record)
                self.assertEqual(real['step'], STOP_STEP)
                self.assertEqual(real['codes'], [STOP_CODE])
                self.assertEqual(real['next'], STOP_STEP)
                self.assertIsNone(real['result'])
                self.assert_nothing_written(ctx, record)
                planned, _ = self.run_one(task_advance.plan_advance, record)
                self.assertEqual((planned['step'], planned['codes'], planned['next']),
                                 (STOP_STEP, [STOP_CODE], STOP_STEP))

    def test_unknown_attempt_with_a_session_holds_the_naming(self):
        live = other_claim(1, 'UNKNOWN')
        live['native_session_id'] = 'session-1'
        record = record_of(live, generic_claim(2, head='b' * 40))
        real, _ = self.run_one(task_advance.advance, record)
        self.assertEqual(real['next'], STOP_STEP)
        self.assertIsNone(real['result'])

    def test_range_stop_at_version_90(self):
        record = record_of(generic_claim(90, head='b' * 40))
        real, ctx = self.run_one(task_advance.advance, record)
        self.assertEqual(real['step'], STOP_STEP)
        self.assertEqual(real['codes'], [STOP_CODE, RANGE_CODE])
        self.assertEqual(real['next'], RANGE_CODE)
        self.assertEqual(real['result'], {'pr': 17, 'head_sha': HEAD,
                                          'after_version': 90, 'version': 91})
        self.assert_nothing_written(ctx, record)
        planned, _ = self.run_one(task_advance.plan_advance, record)
        self.assertEqual((planned['step'], planned['codes'], planned['next']),
                         (STOP_STEP, [STOP_CODE, RANGE_CODE], RANGE_CODE))

    def test_version_89_still_names_version_90(self):
        record = record_of(generic_claim(89, head='b' * 40))
        self.stop_both(record, after=89, version=90)

    def test_ruling_claim_version_is_counted(self):
        ruling = {'executor_task': 'executor-1', 'pr': 17, 'head_sha': HEAD, 'version': 91,
                  'state': 'COMPLETED', 'purpose': 'dispute_ruling'}
        record = record_of(generic_claim(1, head='b' * 40), ruling)
        real, _ = self.run_one(task_advance.advance, record)
        self.assertEqual(real['codes'], [STOP_CODE, RANGE_CODE])
        self.assertEqual(real['next'], RANGE_CODE)


class UnchangedBehaviourTests(_Base):
    """Acceptance 4 and 5: only the claim's own stored result gets this stop."""

    def test_recordable_codex_pass_and_fail_record_as_before(self):
        for verdict, state in (('PASS', 'REVIEW_PASS'), ('FAIL', 'REVIEW_FAIL')):
            with self.subTest(verdict=verdict):
                record = record_of(post_tests.codex_claim(verdict), profile='claude')
                real, ctx = self.run_one(task_advance.advance, record)
                self.assertEqual(real['step'], 'RECORD_REVIEW_RESULT')
                self.assertEqual(real['codes'], [])
                self.assertEqual(real['next'], 'RECORD_REVIEW_RESULT')
                self.assertEqual(real['result']['state'], state)
                self.assertEqual(real['result']['comment_id'], 321)
                self.assertEqual(len(ctx.posted), 1)
                self.assertEqual(ctx.calls.count('store.record_completion_event'), 1)
                planned, _ = self.run_one(task_advance.plan_advance, record)
                self.assertEqual(planned['step'], 'RECORD_REVIEW_RESULT')
                self.assertEqual(planned['codes'], [])
                self.assertNotIn('next', planned)

    def test_recordable_generic_claim_is_not_a_stop(self):
        record = record_of(generic_claim())
        self.assertFalse(task_advance._completed_result_unrecordable(
            record, record['review_dispatch_claim'][0], 'executor-1'))
        planned, _ = self.run_one(task_advance.plan_advance, record)
        self.assertEqual(planned['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(planned['codes'], [])
        self.assertNotIn('next', planned)

    def test_github_comment_shape_refusal_is_unchanged(self):
        claim = post_tests.codex_claim('FAIL')
        claim['state'] = 'DISPATCHED'
        del claim['review_result']
        record = record_of(claim)
        good = post_tests.posted(5, claude_text('FAIL'))
        bad_comments = {
            'no_comment_id': post_tests.posted(None, claude_text('FAIL')),
            'negative_comment_id': post_tests.posted(-4, claude_text('FAIL')),
            'no_created_at': {key: value for key, value in good.items()
                              if key != 'created_at'},
            'empty_updated_at': dict(good, updated_at=''),
        }
        for name, comment in bad_comments.items():
            with self.subTest(case=name):
                real, ctx = self.run_one(task_advance.advance, record, comments=[comment])
                self.assertEqual(real['step'], 'RECORD_REVIEW_RESULT')
                self.assertEqual(real['codes'], ['REVIEW_RESULT_INVALID'])
                self.assertEqual(real['next'], 'RECORD_REVIEW_RESULT')
                self.assertIsNone(real['result'])
                self.assertNotIn(STOP_CODE, real['codes'])
                self.assertNotIn('store.record_completion_event', ctx.calls)

    def test_invalid_code_with_a_valid_stored_result_is_unchanged(self):
        # The stored result is recordable, so a REVIEW_RESULT_INVALID from
        # anything else is not this stop.
        def refuse(**_kwargs):
            error = LLMToolError('Review result is unavailable; details omitted')
            error.review_dispatch_code = 'REVIEW_RESULT_INVALID'
            raise error

        record = record_of(generic_claim())
        real, ctx = self.run_one(task_advance.advance, record, record_call=refuse)
        self.assertEqual(real['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(real['codes'], ['REVIEW_RESULT_INVALID'])
        self.assertEqual(real['next'], 'RECORD_REVIEW_RESULT')
        self.assertIsNone(real['result'])

    def test_other_refusal_codes_keep_their_handling_for_a_bad_stored_result(self):
        record = record_of(generic_claim(head='b' * 40))
        for code in ('REVIEW_RESULT_TASK_INVALID', 'REVIEW_RESULT_CLAIM_INVALID',
                     'REVIEW_RESULT_COMMENTS_INVALID', 'REVIEW_KIND_UNSUPPORTED'):
            with self.subTest(code=code):
                def refuse(**_kwargs):
                    error = LLMToolError('Review result is unavailable; details omitted')
                    error.review_dispatch_code = code
                    raise error

                real, _ = self.run_one(task_advance.advance, record, record_call=refuse)
                self.assertEqual(real['step'], 'RECORD_REVIEW_RESULT')
                self.assertEqual(real['codes'], [code])
                self.assertEqual(real['next'], 'RECORD_REVIEW_RESULT')

    def test_claim_stamp_that_is_not_a_string_is_not_this_stop(self):
        # The check would fail on the claim stamp, not on the stored result.
        for stamp in (None, '', 7):
            with self.subTest(stamp=stamp):
                claim = generic_claim(head='b' * 40)
                claim['updated_at'] = stamp
                record = record_of(claim)
                self.assertFalse(task_advance._completed_result_unrecordable(
                    record, claim, 'executor-1'))

    def test_only_a_completed_formal_claim_qualifies(self):
        bad = generic_claim(head='b' * 40)
        record = record_of(bad)
        self.assertTrue(task_advance._completed_result_unrecordable(
            record, bad, 'executor-1'))
        for change in ({'state': 'DISPATCHED'}, {'state': 'UNKNOWN'},
                       {'purpose': 'dispute_ruling'}, {'version': True}):
            with self.subTest(change=change):
                other = dict(bad, **change)
                self.assertFalse(task_advance._completed_result_unrecordable(
                    record_of(other), other, 'executor-1'))
        self.assertFalse(task_advance._completed_result_unrecordable(
            record, bad, 'another-executor'))
        self.assertFalse(task_advance._completed_result_unrecordable(
            dict(record, schema_version=1), bad, 'executor-1'))

    def test_unknown_claim_naming_is_unchanged(self):
        unknown = other_claim(1, 'UNKNOWN')
        unknown['native_session_id'] = None
        record = record_of(unknown)
        self.assertEqual(task_advance._unknown_claim_next_dispatch(record, unknown),
                         {'version': 2})


if __name__ == '__main__':
    unittest.main()
