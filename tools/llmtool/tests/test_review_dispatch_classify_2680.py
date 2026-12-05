"""#2680: three review_dispatch readers classify through review_classify.

The readers are ``_match_posted``, ``_replays_bound_verdict`` and
``_review_return``. For a claim review_classify recognises (formal, security
or ruling, with a version it returns) each behaves as before. For a claim it
answers unknown for, the reader builds no result from that claim's kind,
version or word, and such a claim is skipped by itself.

The text screen is injected (patched) where ``_review_return`` reaches it; the
real return shape is still checked. No credential-shaped string is used.
"""

import unittest
from unittest import mock

from llmtool import review_classify, review_dispatch


HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40
EXECUTOR = 'executor-task'
LOGIN = 'review-bot'
BINDING = 'Binding: task=t1 run=r1'
TEXT = 'Review text\n' + BINDING


def _formal(**extra):
    claim = {'executor_task': EXECUTOR, 'pr': 7, 'head_sha': HEAD, 'version': 1,
             'state': 'COMPLETED', 'review_kind': 'formal'}
    claim.update(extra)
    return claim


def _security(**extra):
    return _formal(version=91, review_kind='security', **extra)


def _ruling(**extra):
    claim = {'purpose': 'dispute_ruling', 'reviewer': 'codex-reviewer', 'pr': 7,
             'version': 2, 'head_sha': HEAD, 'state': 'COMPLETED',
             'executor_task': EXECUTOR,
             'dispute': {'pr': 7, 'finding_id': 'F1', 'head_sha': HEAD,
                         'review_version': 1, 'dispute_text_sha256': 'c' * 64}}
    claim.update(extra)
    return claim


def _unknown_claims():
    """Claims review_classify answers unknown for, each otherwise matching."""
    base = _formal()
    other_kind = dict(base, review_kind='other')
    future_purpose = dict(base, purpose='future_purpose')
    future_purpose.pop('review_kind')
    no_kind_high = dict(base, version=95)
    no_kind_high.pop('review_kind')
    broken_ruling = _ruling(reviewer='someone-else')
    return {'review_kind other': other_kind, 'purpose future_purpose': future_purpose,
            'no review_kind, version 95': no_kind_high, 'broken ruling': broken_ruling}


def _comment(body=TEXT, login=LOGIN, comment_id=11):
    return {'id': comment_id, 'user': {'login': login}, 'body': body}


def _screen(text, limit):
    return text


class UnknownClaimFixtureTests(unittest.TestCase):
    def test_fixtures_classify_as_named(self):
        self.assertEqual(review_classify.classify_item_kind(_formal()), 'formal')
        self.assertEqual(review_classify.classify_item_kind(_security()), 'security')
        self.assertEqual(review_classify.classify_item_kind(_ruling()), 'ruling')
        for name, claim in _unknown_claims().items():
            with self.subTest(name=name):
                self.assertEqual(review_classify.classify_item_kind(claim), 'unknown')


class ReviewReturnTests(unittest.TestCase):
    def call(self, claim, result):
        with mock.patch('llmtool.task_submission_cli._screen_text',
                        side_effect=_screen) as screen:
            output = review_dispatch._review_return(claim, result)
        return output, screen

    def test_recognised_claim_returns_each_listed_word_unchanged(self):
        for claim in (_formal(), _security()):
            for word in ('PASS', 'FIX', 'FAIL', 'BLOCKED'):
                with self.subTest(kind=claim['review_kind'], word=word):
                    result = {'verdict': word, 'review_text': 'body'}
                    output, screen = self.call(dict(claim, review_result=result), result)
                    self.assertEqual(output['verdict'], word)
                    self.assertEqual(output['review_text'], 'body')
                    self.assertNotIn('review_result', output)
                    self.assertNotIn('review_dispatch_code', output)
                    screen.assert_called_once_with('body', 65536)

    def test_blocked_with_empty_text_is_withheld(self):
        result = {'verdict': 'BLOCKED', 'review_text': ''}
        output, screen = self.call(_formal(), result)
        self.assertEqual(output['verdict'], 'BLOCKED')
        self.assertEqual(output['review_dispatch_code'], 'REVIEW_TEXT_WITHHELD')
        self.assertNotIn('review_text', output)
        screen.assert_not_called()

    def test_screen_refusal_still_gives_blocked(self):
        from llmtool.errors import LLMToolError
        result = {'verdict': 'PASS', 'review_text': 'body'}
        with mock.patch('llmtool.task_submission_cli._screen_text',
                        side_effect=LLMToolError('refused')):
            output = review_dispatch._review_return(_formal(), result)
        self.assertEqual(output['verdict'], 'BLOCKED')
        self.assertEqual(output['review_dispatch_code'], 'REVIEW_TEXT_WITHHELD')

    def test_unknown_claim_builds_no_verdict(self):
        result = {'verdict': 'PASS', 'review_text': 'body'}
        for name, claim in _unknown_claims().items():
            with self.subTest(name=name):
                output, screen = self.call(claim, result)
                self.assertEqual(output['verdict'], 'BLOCKED')
                self.assertEqual(output['review_dispatch_code'], 'REVIEW_VERDICT_UNKNOWN')
                self.assertNotIn('review_text', output)
                screen.assert_not_called()

    def test_unlisted_word_or_result_shape_builds_no_verdict(self):
        for result in ({'verdict': 'MAYBE', 'review_text': 'body'},
                       {'verdict': 'pass', 'review_text': 'body'},
                       {'verdict': 'PASS ', 'review_text': 'body'},
                       {'verdict': 'REVIEW_PASS', 'review_text': 'body'},
                       {'verdict': 'RULING', 'review_text': 'body'},
                       {'verdict': None, 'review_text': 'body'},
                       {'review_text': 'body'},
                       None, ['PASS']):
            with self.subTest(result=result):
                output, screen = self.call(_formal(), result)
                self.assertEqual(output['verdict'], 'BLOCKED')
                self.assertEqual(output['review_dispatch_code'], 'REVIEW_VERDICT_UNKNOWN')
                self.assertNotIn('review_text', output)
                screen.assert_not_called()

    def test_kind_decision_comes_from_review_classify(self):
        result = {'verdict': 'PASS', 'review_text': 'body'}
        with mock.patch.object(review_dispatch.review_classify, 'classify_item_kind',
                               return_value=review_classify.UNKNOWN):
            output, _ = self.call(_formal(), result)
        self.assertEqual(output['review_dispatch_code'], 'REVIEW_VERDICT_UNKNOWN')

    def test_unknown_version_builds_no_verdict(self):
        result = {'verdict': 'PASS', 'review_text': 'body'}
        for version in (True, 0, 10000, '1', None):
            for claim in (_formal(version=version), dict(_security(), version=version)):
                with self.subTest(kind=claim['review_kind'], version=version):
                    output, screen = self.call(claim, result)
                    self.assertEqual(output['verdict'], 'BLOCKED')
                    self.assertEqual(output['review_dispatch_code'],
                                     'REVIEW_VERDICT_UNKNOWN')
                    self.assertNotIn('review_text', output)
                    screen.assert_not_called()

    def test_version_decision_comes_from_review_classify(self):
        result = {'verdict': 'PASS', 'review_text': 'body'}
        with mock.patch.object(review_dispatch.review_classify, 'classify_item_version',
                               return_value=review_classify.UNKNOWN):
            output, screen = self.call(_formal(), result)
        self.assertEqual(output['verdict'], 'BLOCKED')
        self.assertEqual(output['review_dispatch_code'], 'REVIEW_VERDICT_UNKNOWN')
        screen.assert_not_called()


class ReplaysBoundVerdictTests(unittest.TestCase):
    def replays(self, claims, version=1):
        record = {'review_dispatch_claim': claims}
        return review_dispatch._replays_bound_verdict(record, EXECUTOR, 7, HEAD, version)

    def stored(self, claim, word='PASS'):
        return dict(claim, review_result={'verdict': word, 'review_text': 'body'})

    def test_recognised_completed_claim_replays(self):
        for word in ('PASS', 'FIX', 'FAIL', 'BLOCKED'):
            with self.subTest(word=word):
                self.assertTrue(self.replays([self.stored(_formal(), word)]))
        self.assertTrue(self.replays([self.stored(_security())], version=91))
        # A single dict (not a list) is read as one claim, as before.
        self.assertTrue(self.replays(self.stored(_formal())))

    def test_recognised_claim_that_does_not_match_does_not_replay(self):
        for claim in (_formal(state='DISPATCHED'), _formal(head_sha=OTHER_HEAD),
                      _formal(pr=8), _formal(executor_task='other'), _formal(version=2)):
            with self.subTest(claim=claim):
                self.assertFalse(self.replays([self.stored(claim)]))
        self.assertFalse(self.replays([_formal()]))
        self.assertFalse(self.replays(None))
        self.assertFalse(self.replays('x'))

    def test_ruling_claim_does_not_replay(self):
        self.assertFalse(self.replays([self.stored(_ruling(version=1), 'RULING')]))

    def test_unknown_claim_does_not_replay(self):
        for name, claim in _unknown_claims().items():
            with self.subTest(name=name):
                version = claim['version']
                self.assertFalse(self.replays([self.stored(claim)], version=version))

    def test_unknown_version_does_not_replay(self):
        self.assertFalse(self.replays([self.stored(_formal(version=True))]))
        self.assertFalse(self.replays([self.stored(_formal(version=0))], version=0))

    def test_unknown_stored_word_or_result_shape_does_not_replay(self):
        # #2680: the stored verdict word is classified; an unlisted word or a
        # review_result that is not a dict gives unknown and is not counted.
        for word in ('MAYBE', 'pass', 'PASS ', 'RULING', 'REVIEW_PASS', None):
            with self.subTest(word=word):
                self.assertFalse(self.replays([self.stored(_formal(), word)]))
                self.assertFalse(self.replays([self.stored(_security(), word)], version=91))
        for result in ({}, ['PASS'], 'PASS', None):
            with self.subTest(result=result):
                self.assertFalse(self.replays([dict(_formal(), review_result=result)]))
        self.assertFalse(self.replays([_formal()]))

    def test_unknown_stored_word_is_skipped_by_itself(self):
        good = self.stored(_formal())
        for bad in (self.stored(_formal(), 'MAYBE'),
                    dict(_formal(), review_result=['PASS']),
                    dict(_formal(), review_result={})):
            with self.subTest(bad=bad['review_result']):
                self.assertTrue(self.replays([bad, good]))
                self.assertTrue(self.replays([good, bad]))
                self.assertFalse(self.replays([bad]))

    def test_word_decision_comes_from_review_classify(self):
        with mock.patch.object(review_dispatch.review_classify, 'classify_stored_verdict',
                               return_value=review_classify.UNKNOWN) as classify:
            self.assertFalse(self.replays([self.stored(_formal())]))
        classify.assert_called()
        with mock.patch.object(review_dispatch.review_classify, 'classify_stored_verdict',
                               return_value=review_classify.WORD_PASS):
            self.assertTrue(self.replays([self.stored(_formal(), 'MAYBE')]))

    def test_untyped_claim_with_listed_word_replays(self):
        # No review_kind, version 1: classified formal; a listed word replays.
        claim = {'executor_task': EXECUTOR, 'pr': 7, 'head_sha': HEAD,
                 'version': 1, 'state': 'COMPLETED',
                 'review_result': {'verdict': 'FAIL', 'review_text': 'body'}}
        self.assertEqual(review_classify.classify_item_kind(claim), 'formal')
        self.assertTrue(self.replays([claim]))
        self.assertTrue(self.replays(claim))

    def test_unknown_claim_is_skipped_by_itself(self):
        good = self.stored(_formal())
        for name, claim in _unknown_claims().items():
            with self.subTest(name=name):
                bad = self.stored(claim)
                self.assertTrue(self.replays([bad, good]))
                self.assertTrue(self.replays([good, bad]))
                self.assertFalse(self.replays([bad, self.stored(_formal(state='CLAIMED'))]))

    def test_kind_decision_comes_from_review_classify(self):
        with mock.patch.object(review_dispatch.review_classify, 'classify_item_kind',
                               return_value=review_classify.UNKNOWN):
            self.assertFalse(self.replays([self.stored(_formal())]))


class MatchPostedTests(unittest.TestCase):
    def match(self, claim, comments=None):
        comments = [_comment()] if comments is None else comments
        return review_dispatch._match_posted(comments, LOGIN, TEXT, BINDING, claim)

    def test_recognised_verdict_claim_matches_its_comment(self):
        for claim in (_formal(), _security()):
            with self.subTest(kind=claim['review_kind']):
                match, conflict, duplicate = self.match(claim)
                self.assertEqual(match, _comment())
                self.assertEqual((conflict, duplicate), (False, False))

    def test_recognised_verdict_claim_reports_duplicate_and_other_login(self):
        self.assertEqual(self.match(_formal(), [_comment(), _comment(comment_id=12)]),
                         (_comment(), False, True))
        self.assertEqual(self.match(_formal(), [_comment(login='someone')]),
                         (None, False, False))

    def test_verdict_path_gets_the_classified_version_and_head(self):
        with mock.patch.object(review_dispatch, '_find_posted_verdict',
                               return_value=('m', False, False)) as find:
            self.assertEqual(self.match(_formal(version=5)), ('m', False, False))
        find.assert_called_once_with([_comment()], LOGIN, TEXT, BINDING, version=5, head=HEAD)

    def test_ruling_claim_takes_the_ruling_path(self):
        with mock.patch.object(review_dispatch, '_find_posted_ruling',
                               return_value=('m', False, False)) as find, \
                mock.patch.object(review_dispatch, '_find_posted_verdict') as verdict:
            self.assertEqual(self.match(_ruling()), ('m', False, False))
        find.assert_called_once_with([_comment()], LOGIN, TEXT, BINDING, finding_id='F1',
                                     pr=7, head=HEAD, review_version=1)
        verdict.assert_not_called()

    def test_unknown_claim_matches_nothing_and_is_a_conflict(self):
        for name, claim in _unknown_claims().items():
            with self.subTest(name=name):
                with mock.patch.object(review_dispatch, '_find_posted_ruling') as ruling, \
                        mock.patch.object(review_dispatch, '_find_posted_verdict') as verdict:
                    self.assertEqual(self.match(claim), (None, True, False))
                ruling.assert_not_called()
                verdict.assert_not_called()
        self.assertEqual(self.match(None), (None, True, False))

    def test_unknown_version_matches_nothing(self):
        for version in (True, 0, 10000, '1', None):
            with self.subTest(version=version):
                self.assertEqual(self.match(_formal(version=version)), (None, True, False))

    def test_kind_decision_comes_from_review_classify(self):
        with mock.patch.object(review_dispatch.review_classify, 'classify_item_kind',
                               return_value=review_classify.UNKNOWN):
            self.assertEqual(self.match(_formal()), (None, True, False))


if __name__ == '__main__':
    unittest.main()
