"""#2680: repair_policy_lineage.review_fail_count classifies through review_classify.

The reader counts review FAILs from the derived ``heads`` map its callers build
and, for in-process callers and tests, from a non-empty sequence of review
claim items. Its outcome words, claim kinds, versions and stored words come
from ``review_classify``, so the tests below compare the reader with the
classifier instead of restating a word set.
"""

import unittest
from unittest.mock import patch

from llmtool import repair_policy, repair_policy_lineage, review_classify


HEAD_A = 'a' * 40
HEAD_B = 'b' * 40
HEAD_C = 'c' * 40


def review_fail_count(source):
    return repair_policy_lineage.review_fail_count(source)


def _claim(head=HEAD_A, *, review_kind='formal', version=1, verdict='FAIL'):
    item = {'head_sha': head, 'version': version,
            'review_result': {'verdict': verdict}}
    if review_kind is not None:
        item['review_kind'] = review_kind
    return item


class ReviewFailCountClassifyTests(unittest.TestCase):
    def test_recognised_outcomes_behave_as_before(self):
        self.assertEqual(review_fail_count({HEAD_A: 'FAIL'}), 1)
        self.assertEqual(
            review_fail_count({HEAD_A: 'FAIL', HEAD_B: 'PASS',
                               HEAD_C: 'FAIL_NO_BLOCKING'}), 1)
        self.assertEqual(
            review_fail_count({HEAD_A: 'FAIL', HEAD_B: 'FAIL'}), 2)
        self.assertEqual(review_fail_count({}), 0)
        self.assertEqual(review_fail_count({HEAD_A: 'PASS'}), 0)
        self.assertEqual(review_fail_count({HEAD_A: 'FAIL_NO_BLOCKING'}), 0)

    def test_unknown_outcome_makes_the_count_unknown(self):
        for word in ('UNKNOWN', 'MAYBE', 'FAILED', 'fail', '', None, 1, True,
                     ['FAIL']):
            with self.subTest(word=word):
                self.assertEqual(review_fail_count({HEAD_A: word}),
                                 repair_policy.UNKNOWN)

    def test_a_non_dict_or_non_string_head_is_unknown(self):
        for heads in (None, [], 'FAIL', {1: 'FAIL'}, {None: 'FAIL'},
                      {HEAD_A: 'FAIL', 1: 'FAIL'}):
            with self.subTest(heads=heads):
                self.assertEqual(review_fail_count(heads), repair_policy.UNKNOWN)

    def test_an_unknown_outcome_beside_a_recognised_one_keeps_the_recognised_result(self):
        # F1: an unknown outcome is skipped; it does not discard a recognised
        # FAIL on another head of the same map.
        self.assertEqual(review_fail_count({HEAD_A: 'FAIL', HEAD_B: 'UNKNOWN'}), 1)
        self.assertEqual(
            review_fail_count({HEAD_A: 'FAIL', HEAD_B: 'UNKNOWN', HEAD_C: 'PASS'}), 1)
        self.assertEqual(review_fail_count({HEAD_A: 'UNKNOWN', HEAD_B: 'FAIL'}),
                         review_fail_count({HEAD_B: 'FAIL'}))
        # No recognised outcome at all stays UNKNOWN, as before.
        self.assertEqual(review_fail_count({HEAD_A: 'UNKNOWN', HEAD_B: 'MAYBE'}),
                         repair_policy.UNKNOWN)

    def test_a_str_subclass_outcome_keeps_the_old_result(self):
        # F2: the old tuple-membership check accepted a str subclass equal to a
        # listed word; the shared classifier keeps that result.
        class Word(str):
            pass

        self.assertEqual(review_fail_count({HEAD_A: Word('FAIL')}), 1)
        self.assertEqual(review_fail_count({HEAD_A: Word('PASS')}), 0)
        self.assertEqual(review_fail_count({HEAD_A: Word('FAIL_NO_BLOCKING')}), 0)
        self.assertEqual(review_fail_count({HEAD_A: Word('MAYBE')}),
                         repair_policy.UNKNOWN)

    def test_the_reader_follows_the_shared_classifier(self):
        for word in ('PASS', 'FAIL', 'FAIL_NO_BLOCKING', 'UNKNOWN', 'MAYBE', None):
            category = review_classify.classify_fail_count_outcome(word)
            expected = (repair_policy.UNKNOWN if category == review_classify.UNKNOWN
                        else int(category == review_classify.WORD_FAIL))
            with self.subTest(word=word):
                self.assertEqual(review_fail_count({HEAD_A: word}), expected)

    def test_the_reader_calls_the_shared_classifier(self):
        # A word the reader itself would not recognise becomes a count only
        # through the classifier's category: the reader compares no word.
        with patch.object(review_classify, 'classify_fail_count_outcome',
                          return_value=review_classify.WORD_FAIL) as classify:
            self.assertEqual(review_fail_count({HEAD_A: 'anything'}), 1)
        classify.assert_called_once_with('anything')

    def test_a_dict_subclass_of_the_heads_map_reads_as_a_plain_dict(self):
        class Heads(dict):
            pass

        plain = {HEAD_A: 'FAIL', HEAD_B: 'PASS', HEAD_C: 'FAIL_NO_BLOCKING'}
        self.assertEqual(review_fail_count(Heads(plain)), review_fail_count(plain))
        self.assertEqual(review_fail_count(Heads(plain)), 1)

    def test_the_public_repair_policy_name_is_the_same_reader(self):
        self.assertIs(repair_policy.review_fail_count,
                      repair_policy_lineage.review_fail_count)
        self.assertEqual(repair_policy.review_fail_count({HEAD_A: 'FAIL'}), 1)


class ReviewFailCountClaimTests(unittest.TestCase):
    """A claim sequence is classified by review_classify, never by the reader."""

    def test_recognised_claims_count_once_per_head(self):
        self.assertEqual(review_fail_count([_claim()]), 1)
        self.assertEqual(
            review_fail_count([_claim(HEAD_A), _claim(HEAD_B, verdict='PASS'),
                               _claim(HEAD_C, verdict='FAIL')]), 2)
        # Two versions FAIL on one head: the head counts once.
        self.assertEqual(
            review_fail_count([_claim(HEAD_A, version=1), _claim(HEAD_A, version=2)]), 1)
        self.assertEqual(review_fail_count([_claim(verdict='PASS')]), 0)

    def test_an_unknown_claim_does_not_stop_a_recognised_claim_on_the_same_head(self):
        unknown_kind = dict(_claim(), review_kind='other')
        self.assertEqual(review_fail_count([unknown_kind, _claim(HEAD_A)]), 1)
        unknown_version = dict(_claim(), version=0)
        self.assertEqual(review_fail_count([unknown_version, _claim(HEAD_A)]), 1)
        unknown_word = _claim(verdict='MAYBE')
        self.assertEqual(review_fail_count([unknown_word, _claim(HEAD_A)]), 1)
        # An unknown claim beside a recognised PASS on the same head is skipped.
        self.assertEqual(
            review_fail_count([dict(_claim(), review_kind='other'),
                               _claim(HEAD_A, verdict='PASS')]), 0)

    def test_an_unknown_claim_is_skipped_by_itself(self):
        self.assertEqual(
            review_fail_count([_claim(HEAD_A),
                               dict(_claim(HEAD_B), review_kind='other')]), 1)
        # With no recognised claim the result stays UNKNOWN, never a silent 0.
        self.assertEqual(review_fail_count([dict(_claim(), review_kind='other')]),
                         repair_policy.UNKNOWN)
        self.assertEqual(review_fail_count([_claim(verdict='MAYBE')]),
                         repair_policy.UNKNOWN)

    def test_the_reader_follows_the_shared_classifiers(self):
        for item in (_claim(), _claim(verdict='PASS'), dict(_claim(), review_kind='other'),
                     dict(_claim(), version=0), _claim(verdict='MAYBE')):
            kind = review_classify.classify_item_kind(item)
            version = review_classify.classify_item_version(item)
            word = review_classify.classify_stored_verdict(item)
            recognised = (kind != review_classify.UNKNOWN and
                          version != review_classify.UNKNOWN and
                          word != review_classify.UNKNOWN)
            expected = (int(word == review_classify.WORD_FAIL) if recognised
                        else repair_policy.UNKNOWN)
            with self.subTest(item=item):
                self.assertEqual(review_fail_count([item]), expected)

    def test_the_reader_calls_the_shared_classifiers(self):
        item = _claim()
        with patch.object(review_classify, 'classify_item_kind',
                          return_value=review_classify.KIND_FORMAL) as kind, \
             patch.object(review_classify, 'classify_item_version',
                          return_value=1) as version, \
             patch.object(review_classify, 'classify_stored_verdict',
                          return_value=review_classify.WORD_FAIL) as word:
            self.assertEqual(review_fail_count([item]), 1)
        kind.assert_called_once_with(item)
        version.assert_called_once_with(item)
        word.assert_called_once_with(item)

    def test_a_dict_subclass_claim_reads_as_a_plain_dict(self):
        # A3: the shared classifiers read a dict subclass like a plain dict.
        class Claim(dict):
            pass

        plain = _claim()
        self.assertEqual(review_fail_count([Claim(plain)]),
                         review_fail_count([plain]))
        self.assertEqual(review_fail_count([Claim(plain)]), 1)


if __name__ == '__main__':
    unittest.main()
