"""#2680: repair_policy_lineage.review_fail_count classifies through review_classify.

The reader counts review FAILs from the derived ``heads`` map. Its outcome
words come from ``review_classify.classify_fail_count_outcome``, so the tests
below compare the reader with the classifier instead of restating a word set.
"""

import unittest
from unittest.mock import patch

from llmtool import repair_policy, repair_policy_lineage, review_classify


HEAD_A = 'a' * 40
HEAD_B = 'b' * 40
HEAD_C = 'c' * 40


def review_fail_count(heads):
    return repair_policy_lineage.review_fail_count(heads)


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


if __name__ == '__main__':
    unittest.main()
