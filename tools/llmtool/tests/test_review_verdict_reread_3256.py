"""#3256: a COMPLETED Codex verdict comment gets a bounded re-read before the stop."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import review_dispatch, task_advance


HEAD = 'a' * 40
TASK = '1' * 32
RUN = '2' * 32
CONTRACT = 'd' * 64
PR = 17
LOGIN = 'reviewer-user'
STAMP = '2026-12-03T00:00:00Z'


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


class VerdictRereadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'tasks'
        self.root.mkdir()
        self.record = record_for(codex_claim())
        self.events = []
        self.posts = []
        self.pauses = []
        self.reads_after_post = 0

    def _store(self):
        outer = self

        class Store:
            root = outer.root

            def get(self, _task_id):
                return outer.record

            def record_completion_event(self, task_id, **event):
                outer.events.append((task_id, dict(event)))
                return {'created': True, 'event': event}

        return Store()

    def _advance(self, *, visible_after_reads, preexisting=None):
        """Fake GitHub: the posted comment shows after N reads that follow the post.

        The post itself returns a body with no comment id, so only a later list
        read can give the id. None means the comment is never listed.
        """
        text = codex_text()
        listed = comment(321, text)

        def github_get(path):
            if not path.startswith('issues/'):
                return []
            if preexisting is not None:
                return [preexisting]
            if not self.posts:
                return []
            self.reads_after_post += 1
            if (visible_after_reads is not None and
                    self.reads_after_post >= visible_after_reads):
                return [listed]
            return []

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
                          return_value=SimpleNamespace(allowed=True)), \
             patch.object(review_dispatch, '_resolve_github_login',
                          return_value=LOGIN), \
             patch.object(review_dispatch, '_create_issue_comment', side_effect=poster):
            return task_advance.advance(
                task_id=TASK, store=self._store(), pr_number=PR,
                github_get=github_get)

    def test_comment_visible_on_second_read_is_recorded(self):
        result = self._advance(visible_after_reads=1)

        self.assertEqual(result['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(result['codes'], [])
        self.assertEqual(result['result']['comment_id'], 321)
        self.assertEqual(result['result']['state'], 'REVIEW_PASS')
        self.assertEqual(len(self.events), 1)
        _, event = self.events[0]
        self.assertEqual(event['source'], 'REVIEWER')
        self.assertEqual(event['source_sha'], HEAD)
        self.assertEqual(event['review_kind'], 'formal')
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.pauses, [task_advance.VERDICT_REREAD_DELAY_SECONDS])

    def test_comment_visible_on_first_read_needs_no_pause(self):
        result = self._advance(visible_after_reads=None,
                               preexisting=comment(321, codex_text()))

        self.assertEqual(result['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(result['result']['comment_id'], 321)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.pauses, [])
        self.assertEqual(len(self.events), 1)

    def test_comment_never_visible_stops_with_corrected_next_action(self):
        result = self._advance(visible_after_reads=None)

        self.assertEqual(result['step'], 'REVIEW_NOT_POSTED')
        self.assertEqual(result['codes'], ['REVIEW_VERDICT_NOT_POSTED'])
        self.assertEqual(result['next'], task_advance.VERDICT_NOT_POSTED_NEXT)
        self.assertNotIn('resume the reviewer', result['next'])
        self.assertIn('task advance', result['next'])
        self.assertEqual(self.events, [])
        self.assertEqual(
            self.pauses,
            [task_advance.VERDICT_REREAD_DELAY_SECONDS] * task_advance.VERDICT_REREAD_COUNT)

    def test_verdict_is_never_posted_twice(self):
        self._advance(visible_after_reads=None)
        self.assertEqual(len(self.posts), 1)

        self.pauses.clear()
        self._advance(visible_after_reads=None)
        self.assertEqual(len(self.posts), 1)

    def test_dispatched_claim_keeps_resume_reviewer_next_action(self):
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
                task_id=TASK, store=self._store(), pr_number=PR,
                reviewer_session_done=True,
                record_review_result_call=lambda **_kwargs: {'state': 'NOT_READY'},
                github_get=lambda _url: [])

        self.assertEqual(result['step'], 'REVIEW_NOT_POSTED')
        self.assertEqual(result['next'], 'resume the reviewer to post its verdict')
        self.assertEqual(result['codes'], ['REVIEW_VERDICT_NOT_POSTED'])


if __name__ == '__main__':
    unittest.main()
