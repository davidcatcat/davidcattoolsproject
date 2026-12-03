"""#3273: an in-progress Codex/AGY verdict post is a wait, not a missing verdict.

All receipts, comments and verdict texts here are synthetic. No test holds a
credential-shaped string; GitHub, the login and the comment poster are faked.
"""

import contextlib
import math
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import review_dispatch, task_advance, task_drive


HEAD = 'a' * 40
TASK = '1' * 32
RUN = '2' * 32
CONTRACT = 'd' * 64
PR = 17
LOGIN = 'reviewer-user'
STAMP = '2026-12-03T00:00:00Z'
STALE = review_dispatch._VERDICT_POST_STALE_SECONDS


def codex_text(version=1):
    return '\n'.join([
        '<!-- activity: type=review_verdict actor=Codex target=PM status=PASS -->',
        f'Verdict: PASS | Version: v{version} | HEAD: {HEAD}',
        'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT',
        f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} '
        f'contract={CONTRACT} head={HEAD}',
    ])


def codex_claim():
    return {
        'executor_task': 'executor-1', 'pr': PR, 'head_sha': HEAD,
        'version': 1, 'state': 'COMPLETED',
        'claimed_at': STAMP, 'updated_at': STAMP,
        'reviewer_task': 'reviewer-1', 'native_session_id': 'session-1',
        'review_result': {
            'task_id': TASK, 'run_id': RUN, 'contract_digest': CONTRACT,
            'head': HEAD, 'verdict': 'PASS', 'review_text': codex_text(),
        },
    }


def record_for(claim):
    return {
        'schema_version': 2, 'task_id': TASK, 'run_id': RUN,
        'pm_session_id': 'pm-session',
        'task_binding': {'contract_digest': CONTRACT},
        'developer': {'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'claude'},
        'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_REVIEW',
                       'evidence': {'result': {'result_head': HEAD}}},
        'review_dispatch_claim': [claim],
        'review_repair_claims': [], 'completion_events': [],
    }


def comment(comment_id, text):
    result = {'body': text, 'created_at': STAMP, 'updated_at': STAMP,
              'user': {'login': LOGIN}}
    if comment_id is not None:
        result['id'] = comment_id
    return result


def stamp(seconds, *, round_up=False):
    """A whole-second UTC stamp; the fraction is dropped, or rounded up."""
    whole = math.ceil(seconds) if round_up else math.floor(seconds)
    return datetime.fromtimestamp(whole, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class _Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'tasks'
        self.root.mkdir()
        self.claim = codex_claim()
        self.record = record_for(self.claim)
        self.events = []
        self.posts = []
        self.pauses = []
        self.allowed = True
        self.reads_after_post = 0
        self.github_get = self.make_github_get()

    def store(self):
        outer = self

        class Store:
            root = outer.root

            def get(self, _task_id):
                return outer.record

            def record_completion_event(self, task_id, **event):
                outer.events.append((task_id, dict(event)))
                return {'created': True, 'event': event}

        return Store()

    def make_github_get(self, *, comments=None, visible_after_reads=None,
                        list_fails=False):
        """Fake GitHub comment list.

        comments: the list every read returns. Otherwise a posted comment shows
        after visible_after_reads reads that follow the post (None: never).
        """
        listed = comment(321, codex_text())

        def github_get(path):
            if not path.startswith('issues/'):
                return []
            if list_fails:
                return None
            if comments is not None:
                return list(comments)
            if not self.posts:
                return []
            self.reads_after_post += 1
            if (visible_after_reads is not None and
                    self.reads_after_post >= visible_after_reads):
                return [listed]
            return []

        return github_get

    @contextlib.contextmanager
    def env(self):
        def poster(_root, _pr, body):
            self.posts.append(body)
            return comment(None, body)

        with patch.object(task_advance, '_d6_snapshot', return_value={
                'root': '/repo/d6', 'result_head': HEAD,
                'recorded_result_head': HEAD, 'dirty': False}), \
             patch.object(task_advance, '_pr_snapshot', return_value={
                'number': PR, 'head': {'sha': HEAD}, 'merged': False}), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_verdict_reread_pause',
                          side_effect=self.pauses.append), \
             patch.object(review_dispatch, '_policy',
                          side_effect=lambda *_a, **_k: SimpleNamespace(
                              allowed=self.allowed)), \
             patch.object(review_dispatch, '_resolve_github_login',
                          return_value=LOGIN), \
             patch.object(review_dispatch, '_create_issue_comment',
                          side_effect=poster):
            yield

    def advance(self):
        with self.env():
            return task_advance.advance(
                task_id=TASK, store=self.store(), pr_number=PR,
                github_get=self.github_get)

    def plan(self):
        with self.env():
            return task_advance.plan_advance(
                task_id=TASK, store=self.store(), pr_number=PR,
                github_get=self.github_get)

    def post_name(self):
        return review_dispatch._verdict_post_name(TASK, self.claim)

    def post_dir(self):
        return review_dispatch._verdict_post_dir(self.store())

    def reserve_caller_post(self, age):
        """Write a synthetic caller POSTING receipt that began ``age`` seconds ago."""
        started = time.time() - age
        output, keep_text = review_dispatch._reserve_caller_post(
            store=self.store(), task_id=TASK, claim=self.claim, text=codex_text(),
            clock=lambda: started)
        self.assertEqual((output, keep_text), ({'state': 'CALLER_POSTING'}, True))
        return started

    def reserve_fractional_post(self):
        """A fresh synthetic receipt whose start time has a half second."""
        started = math.floor(time.time()) - 10 + 0.5
        output, keep_text = review_dispatch._reserve_caller_post(
            store=self.store(), task_id=TASK, claim=self.claim, text=codex_text(),
            clock=lambda: started)
        self.assertEqual((output, keep_text), ({'state': 'CALLER_POSTING'}, True))
        self.assertEqual(self.receipt()['started_at'], started)
        return started

    def assert_fractional_wait(self, wait, started):
        """The takeover time is the next whole second, never earlier than real."""
        self.assertNotEqual(started, math.floor(started))
        takeover = stamp(started + STALE, round_up=True)
        self.assertEqual(wait['receipt_started_at'], stamp(started))
        self.assertEqual(wait['earliest_takeover_at'], takeover)
        shown = datetime.strptime(takeover, '%Y-%m-%dT%H:%M:%SZ').replace(
            tzinfo=timezone.utc).timestamp()
        self.assertGreaterEqual(shown, started + STALE)
        self.assertLess(shown - (started + STALE), 1)
        # Exactly the next whole second: x.5 + 300 shows as x + 301.
        self.assertEqual(shown, math.floor(started) + STALE + 1)

    def receipt(self):
        return review_dispatch._read_receipt(self.post_dir(), self.post_name())

    def hold_lock(self):
        fd = review_dispatch._acquire_post_lock(self.post_dir(), self.post_name())
        self.assertIsNotNone(fd)
        self.addCleanup(os.close, fd)

    def age_receipt(self, age):
        """Make the stored receipt older, as time passing would."""
        receipt = self.receipt()
        review_dispatch._write_receipt(
            self.post_dir(), self.post_name(),
            dict(receipt, started_at=time.time() - age))


class WaitResultTests(_Base):
    def test_fresh_caller_receipt_names_the_wait_and_earliest_takeover(self):
        started = self.reserve_caller_post(age=10)

        result = self.advance()

        self.assertEqual(result['step'], task_advance.VERDICT_POST_WAIT_STEP)
        self.assertEqual(result['step'], 'WAITING_VERDICT_POST')
        self.assertEqual(result['codes'], ['REVIEW_VERDICT_POST_IN_PROGRESS'])
        self.assertNotIn('REVIEW_VERDICT_NOT_POSTED', result['codes'])
        self.assertNotEqual(result['step'], 'REVIEW_NOT_POSTED')
        wait = result['result']['verdict_post']
        self.assertEqual(wait, {
            'state': 'IN_PROGRESS',
            'receipt_started_at': stamp(started),
            'earliest_takeover_at': stamp(started + STALE, round_up=True),
        })
        self.assertIn(stamp(started + STALE, round_up=True), result['next'])
        self.assertNotEqual(result['next'], task_advance.VERDICT_NOT_POSTED_NEXT)
        # The result still names the claim, and nothing was posted or recorded.
        self.assertEqual(result['result']['pr'], PR)
        self.assertEqual(result['result']['head_sha'], HEAD)
        self.assertEqual(result['result']['version'], 1)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.events, [])
        # The receipt is untouched: still the caller's, still POSTING.
        self.assertEqual(self.receipt()['owner'], 'caller')
        self.assertEqual(self.receipt()['state'], 'POSTING')
        self.assertEqual(self.receipt()['started_at'], started)

    def test_fractional_start_never_shows_a_takeover_time_that_is_too_early(self):
        started = self.reserve_fractional_post()

        result = self.advance()

        self.assertEqual(result['step'], 'WAITING_VERDICT_POST')
        wait = result['result']['verdict_post']
        self.assert_fractional_wait(wait, started)
        self.assertIn(wait['earliest_takeover_at'], result['next'])
        self.assertEqual(self.posts, [])

    def test_whole_second_start_shows_the_exact_takeover_time(self):
        started = float(math.floor(time.time()) - 10)
        review_dispatch._reserve_caller_post(
            store=self.store(), task_id=TASK, claim=self.claim, text=codex_text(),
            clock=lambda: started)

        wait = self.advance()['result']['verdict_post']

        self.assertEqual(wait['earliest_takeover_at'], stamp(started + STALE))
        self.assertEqual(wait['receipt_started_at'], stamp(started))

    def test_stale_window_is_unchanged(self):
        self.assertEqual(review_dispatch._VERDICT_POST_STALE_SECONDS, 300)

    def test_held_lock_says_in_progress_without_a_time(self):
        self.hold_lock()

        result = self.advance()

        self.assertEqual(result['step'], 'WAITING_VERDICT_POST')
        self.assertEqual(result['codes'], ['REVIEW_VERDICT_POST_IN_PROGRESS'])
        self.assertEqual(result['result']['verdict_post'], {'state': 'IN_PROGRESS'})
        self.assertNotIn('earliest_takeover_at', result['result']['verdict_post'])
        self.assertEqual(result['next'], task_advance.VERDICT_POST_IN_PROGRESS_NEXT)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.events, [])

    def test_post_guard_carries_the_start_time_only_when_asked(self):
        started = self.reserve_caller_post(age=10)

        def never(*_args, **_kwargs):
            raise AssertionError('a fresh caller receipt must not list or post')

        common = dict(
            store=self.store(), task=self.record, task_id=TASK, claim=self.claim,
            text=codex_text(), login_resolver=lambda: LOGIN, root='/repo/d6',
            lister=never, poster=never, clock=time.time, allowed=lambda: True)
        self.assertEqual(review_dispatch._ensure_verdict_posted(**common),
                         {'state': 'IN_PROGRESS'})
        self.assertEqual(
            review_dispatch._ensure_verdict_posted(report_start=True, **common),
            {'state': 'IN_PROGRESS', 'started_at': started})

    def test_stale_receipt_is_taken_over_and_matched(self):
        self.reserve_caller_post(age=STALE + 100)
        self.github_get = self.make_github_get(comments=[comment(321, codex_text())])

        result = self.advance()

        self.assertEqual(result['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(result['codes'], [])
        self.assertEqual(result['result']['comment_id'], 321)
        self.assertEqual(len(self.events), 1)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.receipt()['owner'], 'dispatch')
        self.assertEqual(self.receipt()['state'], 'POSTED')

    def test_stale_receipt_without_a_comment_posts_exactly_once(self):
        self.reserve_caller_post(age=STALE + 100)
        self.github_get = self.make_github_get(visible_after_reads=1)

        result = self.advance()

        self.assertEqual(self.posts, [codex_text()])
        self.assertEqual(result['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(result['result']['comment_id'], 321)
        # A second advance finds the posted comment and never posts again.
        self.advance()
        self.assertEqual(len(self.posts), 1)

    def test_just_inside_the_window_still_waits_and_just_outside_takes_over(self):
        self.reserve_caller_post(age=STALE - 30)
        self.assertEqual(self.advance()['step'], 'WAITING_VERDICT_POST')
        self.age_receipt(STALE + 5)
        self.github_get = self.make_github_get(comments=[comment(321, codex_text())])
        self.assertEqual(self.advance()['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(self.posts, [])


class OtherCausesUnchangedTests(_Base):
    def assert_not_posted_stop(self, result):
        self.assertEqual(result['step'], 'REVIEW_NOT_POSTED')
        self.assertIn('REVIEW_VERDICT_NOT_POSTED', result['codes'])
        self.assertNotIn('REVIEW_VERDICT_POST_IN_PROGRESS', result['codes'])
        self.assertEqual(result['next'], task_advance.VERDICT_NOT_POSTED_NEXT)
        self.assertNotIn('verdict_post', result['result'])
        self.assertEqual(self.events, [])

    def test_list_failure(self):
        self.github_get = self.make_github_get(list_fails=True)
        result = self.advance()
        self.assert_not_posted_stop(result)
        self.assertEqual(self.posts, [])

    def test_conflicting_comment(self):
        self.github_get = self.make_github_get(
            comments=[comment(7, codex_text() + '\nedited')])
        result = self.advance()
        self.assert_not_posted_stop(result)
        self.assertEqual(self.posts, [])

    def test_not_allowed(self):
        self.allowed = False
        self.github_get = self.make_github_get(comments=[])
        result = self.advance()
        self.assert_not_posted_stop(result)
        self.assertEqual(self.posts, [])

    def test_fenced_refusal(self):
        # A newer attempt claims the post between this owner's list and its post,
        # so the fence refuses (VERDICT_POST_FENCED) and nothing is posted.
        newer = dict(
            review_dispatch._receipt_identity(TASK, self.claim, codex_text()),
            state='POSTING', owner='dispatch', attempt='f' * 32,
            started_at=time.time(), updated_at=time.time())
        claimed = []

        def github_get(path):
            if not path.startswith('issues/'):
                return []
            current = self.receipt()
            if (not claimed and type(current) is dict and
                    current.get('state') == 'POSTING' and
                    current.get('owner') == 'dispatch'):
                claimed.append(True)
                review_dispatch._write_receipt(
                    self.post_dir(), self.post_name(), newer)
            return []

        self.github_get = github_get
        result = self.advance()
        self.assert_not_posted_stop(result)
        self.assertEqual(claimed, [True])
        self.assertEqual(self.posts, [])
        # The newer attempt's receipt is left exactly as it wrote it.
        self.assertEqual(self.receipt(), newer)

    def test_posted_but_never_listed_is_unverified(self):
        self.github_get = self.make_github_get(visible_after_reads=None)
        result = self.advance()
        self.assert_not_posted_stop(result)
        self.assertEqual(len(self.posts), 1)
        # The stop keeps the #3256 re-read count.
        self.assertEqual(
            self.pauses,
            [task_advance.VERDICT_REREAD_DELAY_SECONDS] * task_advance.VERDICT_REREAD_COUNT)

    def test_dispatched_claim_keeps_the_resume_reviewer_stop(self):
        claim = codex_claim()
        claim['state'] = 'DISPATCHED'
        claim.pop('review_result')
        self.record = record_for(claim)
        with patch.object(task_advance, '_d6_snapshot', return_value={
                'root': '/repo/d6', 'result_head': HEAD,
                'recorded_result_head': HEAD, 'dirty': False}), \
             patch.object(task_advance, '_pr_snapshot', return_value={
                'number': PR, 'head': {'sha': HEAD}, 'merged': False}), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=TASK, store=self.store(), pr_number=PR,
                reviewer_session_done=True,
                record_review_result_call=lambda **_kwargs: {'state': 'NOT_READY'},
                github_get=lambda _url: [])
        self.assertEqual(result['step'], 'REVIEW_NOT_POSTED')
        self.assertEqual(result['next'], 'resume the reviewer to post its verdict')
        self.assertEqual(result['codes'], ['REVIEW_VERDICT_NOT_POSTED'])


class PlanTests(_Base):
    def test_plan_and_advance_round_a_fractional_takeover_time_up(self):
        started = self.reserve_fractional_post()

        planned = self.plan()
        real = self.advance()

        self.assert_fractional_wait(planned['result']['verdict_post'], started)
        self.assert_fractional_wait(real['result']['verdict_post'], started)
        self.assertEqual(planned['result']['verdict_post'],
                         real['result']['verdict_post'])
        self.assertEqual(planned['next'], real['next'])

    def test_plan_shows_the_same_wait_for_a_fresh_caller_receipt(self):
        started = self.reserve_caller_post(age=10)

        planned = self.plan()
        real = self.advance()

        self.assertTrue(planned['plan'])
        self.assertEqual(planned['step'], 'WAITING_VERDICT_POST')
        self.assertEqual(planned['codes'], ['REVIEW_VERDICT_POST_IN_PROGRESS'])
        self.assertEqual(planned['result']['verdict_post'], {
            'state': 'IN_PROGRESS',
            'receipt_started_at': stamp(started),
            'earliest_takeover_at': stamp(started + STALE, round_up=True),
        })
        self.assertEqual(planned['result']['verdict_post'],
                         real['result']['verdict_post'])
        self.assertEqual(planned['next'], real['next'])
        self.assertEqual(planned['step'], real['step'])
        self.assertEqual(self.posts, [])
        self.assertEqual(self.receipt()['state'], 'POSTING')

    def test_plan_shows_the_same_wait_for_a_held_lock_without_a_receipt(self):
        self.hold_lock()
        self.assertIsNone(self.receipt())

        planned = self.plan()
        real = self.advance()

        self.assertTrue(planned['plan'])
        self.assertEqual(planned['step'], 'WAITING_VERDICT_POST')
        self.assertEqual(planned['codes'], ['REVIEW_VERDICT_POST_IN_PROGRESS'])
        self.assertEqual(planned['result']['verdict_post'], {'state': 'IN_PROGRESS'})
        self.assertNotIn('earliest_takeover_at', planned['result']['verdict_post'])
        self.assertEqual(planned['next'], task_advance.VERDICT_POST_IN_PROGRESS_NEXT)
        self.assertEqual(planned['result']['verdict_post'],
                         real['result']['verdict_post'])
        self.assertEqual(planned['step'], real['step'])
        self.assertEqual(planned['codes'], real['codes'])
        self.assertEqual(planned['next'], real['next'])
        self.assertEqual(self.posts, [])
        self.assertEqual(self.events, [])
        self.assertIsNone(self.receipt())

    def test_plan_with_a_held_lock_and_a_fresh_receipt_names_no_time(self):
        self.reserve_caller_post(age=10)
        self.hold_lock()

        planned = self.plan()
        real = self.advance()

        self.assertEqual(planned['step'], 'WAITING_VERDICT_POST')
        self.assertEqual(planned['result']['verdict_post'], {'state': 'IN_PROGRESS'})
        self.assertEqual(planned['result']['verdict_post'],
                         real['result']['verdict_post'])
        self.assertEqual(self.posts, [])

    def test_plan_does_not_keep_the_lock_it_probed(self):
        # An unheld existing lock file: the plan must neither report a wait nor
        # leave the lock held for the real poster.
        fd = review_dispatch._acquire_post_lock(self.post_dir(), self.post_name())
        self.assertIsNotNone(fd)
        os.close(fd)

        planned = self.plan()

        self.assertEqual(planned['step'], 'RECORD_REVIEW_RESULT')
        again = review_dispatch._acquire_post_lock(self.post_dir(), self.post_name())
        self.assertIsNotNone(again)
        os.close(again)
        self.assertEqual(self.posts, [])

    def test_plan_without_a_receipt_keeps_the_record_step_and_writes_nothing(self):
        planned = self.plan()

        self.assertEqual(planned['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(planned['codes'], [])
        self.assertFalse((self.root.parent / review_dispatch._VERDICT_POSTS_DIR).exists())
        self.assertEqual(self.posts, [])
        self.assertEqual(self.events, [])

    def test_plan_with_a_stale_receipt_does_not_report_a_wait(self):
        self.reserve_caller_post(age=STALE + 100)

        planned = self.plan()

        self.assertEqual(planned['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(self.receipt()['owner'], 'caller')
        self.assertEqual(self.posts, [])


class DriveTests(_Base):
    def drive(self, *, max_steps, sleep, poll_seconds=1, advance_call=None,
              quota_read=None):
        def advance(**kwargs):
            return task_advance.advance(**kwargs)

        return task_drive.drive(
            task_id=TASK, store=self.store(), max_steps=max_steps,
            poll_seconds=poll_seconds, github_get=self.github_get,
            advance_call=advance_call or advance,
            quota_read=quota_read or (lambda: None), sleep=sleep,
            code_tree_read=lambda: 'e' * 64)

    def test_waiting_step_is_a_drive_wait(self):
        self.assertIn(task_advance.VERDICT_POST_WAIT_STEP, task_drive._WAITING_STEPS)
        self.assertNotIn('REVIEW_NOT_POSTED', task_drive._WAITING_STEPS)

    def test_drive_waits_then_continues_after_takeover(self):
        self.reserve_caller_post(age=10)
        seen = []
        slept = []

        def sleep(seconds):
            # Time passes during the wait: the caller's receipt becomes stale,
            # and the comment the caller posted is now listed.
            slept.append(seconds)
            self.age_receipt(STALE + 100)
            self.github_get = self.make_github_get(comments=[comment(321, codex_text())])

        def advance(**kwargs):
            if len(seen) == 2:
                seen.append(None)
                return {'task_id': TASK, 'step': 'READY_FOR_INTEGRATION', 'codes': []}
            result = task_advance.advance(**dict(kwargs, github_get=self.github_get))
            seen.append(result)
            return result

        with self.env():
            result = self.drive(max_steps=5, sleep=sleep, advance_call=advance)

        self.assertEqual(seen[0]['step'], 'WAITING_VERDICT_POST')
        self.assertEqual(seen[1]['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(seen[1]['result']['comment_id'], 321)
        self.assertEqual(slept, [1])
        self.assertEqual(result['step'], 'READY_FOR_INTEGRATION')
        # The wait is not a completed step; the record and the ready step are.
        self.assertEqual(result['steps'], 2)
        self.assertEqual(self.posts, [])
        self.assertEqual(len(self.events), 1)

    def test_drive_does_not_hand_back_while_the_wait_lasts(self):
        self.reserve_caller_post(age=10)
        slept = []

        with self.env():
            result = self.drive(max_steps=3, sleep=slept.append)

        self.assertNotEqual(result['step'], 'WAITING_VERDICT_POST')
        self.assertNotEqual(result['step'], 'REVIEW_NOT_POSTED')
        # Bounded by max steps: the usual back-off, no pause after the last call.
        self.assertEqual(result['step'], 'MAX_STEPS')
        self.assertEqual(slept, [1, 2])
        self.assertEqual(result['steps'], 0)
        self.assertEqual(result['codes'], ['REVIEW_VERDICT_POST_IN_PROGRESS'])
        self.assertEqual(result['result']['verdict_post']['state'], 'IN_PROGRESS')
        self.assertEqual(self.posts, [])
        self.assertEqual(self.events, [])

    def test_drive_stops_on_low_github_quota_during_the_wait(self):
        self.reserve_caller_post(age=10)
        slept = []

        def low_quota():
            return {'core': {'remaining': 0, 'reset': 1700000100},
                    'graphql': {'remaining': 5000, 'reset': 1700000200}}

        with self.env():
            result = self.drive(max_steps=5, sleep=slept.append, quota_read=low_quota)

        self.assertEqual(result['step'], 'WAITING_GITHUB_QUOTA')
        self.assertEqual(slept, [])
        self.assertEqual(result['result']['last_result']['step'], 'WAITING_VERDICT_POST')

    def test_drive_still_hands_back_the_other_not_posted_causes(self):
        self.github_get = self.make_github_get(list_fails=True)
        slept = []

        with self.env():
            result = self.drive(max_steps=5, sleep=slept.append)

        self.assertEqual(result['step'], 'REVIEW_NOT_POSTED')
        self.assertEqual(slept, [])
        self.assertEqual(self.posts, [])


if __name__ == '__main__':
    unittest.main()
