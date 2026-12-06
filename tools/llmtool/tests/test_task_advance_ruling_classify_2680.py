"""#2680: task_advance._is_ruling_claim takes its decision from review_classify.

The ruling-claim predicate of task_advance (section 4.3 of
docs/design/review-reader-inventory-2680.md) decides, for the one claim it is
given, whether a step may choose it. The kind comes from
review_classify.classify_item_kind: a formal or security claim is not a ruling
claim; a ruling claim is one; a claim of unrecognised kind is treated as one,
so _non_ruling_claims never offers it to a step (fail-closed).

No test here holds a credential-shaped string; the values are synthetic claim
shapes built at run time.
"""

import unittest
from unittest import mock

from llmtool import review_classify, task_advance


# Built at run time: synthetic claim shapes, not real hashes.
HEAD = 'ab' * 20
OTHER_HEAD = 'cd' * 20
TEXT_HASH = '0123456789abcdef' * 4


class _ClaimDict(dict):
    """A dict subclass: stored records never decode to one."""


class _KindStr(str):
    pass


def _formal(version=3, **changes):
    claim = {'executor_task': 'task-a', 'pr': 7, 'head_sha': HEAD,
             'version': version, 'state': 'COMPLETED'}
    claim.update(changes)
    return claim


def _ruling(**changes):
    claim = {'executor_task': 'task-a', 'pr': 7, 'head_sha': HEAD,
             'version': 4, 'state': 'COMPLETED', 'purpose': 'dispute_ruling',
             'reviewer': 'codex-reviewer',
             'dispute': {'pr': 7, 'finding_id': 'F1', 'head_sha': HEAD,
                         'review_version': 3, 'dispute_text_sha256': TEXT_HASH}}
    claim.update(changes)
    return claim


def _without(claim, key):
    claim = dict(claim)
    del claim[key]
    return claim


# (label, claim, old result on main, new result). The old result is the one
# the former `type(claim) is dict and 'purpose' in claim` test gave.
CASES = (
    ('unkinded formal', _formal(), False, False),
    ('review_kind formal', _formal(review_kind='formal'), False, False),
    ('review_kind security', _formal(version=91, review_kind='security'),
     False, False),
    ('stored ruling', _ruling(), True, True),
    ('purpose other value', _ruling(purpose='other'), True, True),
    ('purpose None', _formal(purpose=None), True, True),
    ('broken ruling shape', _ruling(reviewer='someone-else'), True, True),
    ('ruling with review_kind', _ruling(review_kind='formal'), True, True),
    # Visible changes: review_classify answers unknown, the old test said
    # "not a ruling claim" because there is no purpose key.
    ('unkinded version 91', _formal(version=91), False, True),
    ('missing version', _without(_formal(), 'version'), False, True),
    ('bool version', _formal(version=True), False, True),
    ('str version', _formal(version='3'), False, True),
    ('unrecognised review_kind', _formal(review_kind='other'), False, True),
    ('review_kind str subclass', _formal(review_kind=_KindStr('formal')),
     False, True),
    ('not a dict: None', None, False, True),
    ('not a dict: str', 'claim', False, True),
    ('not a dict: list', [('pr', 7)], False, True),
)


class IsRulingClaimTest(unittest.TestCase):

    def test_each_case_gives_its_new_result(self):
        for label, claim, _old, new in CASES:
            with self.subTest(label):
                self.assertIs(task_advance._is_ruling_claim(claim), new)

    def test_result_follows_the_shared_kind(self):
        for label, claim, _old, _new in CASES:
            with self.subTest(label):
                kind = review_classify.classify_item_kind(claim)
                self.assertIs(task_advance._is_ruling_claim(claim),
                              kind not in (review_classify.KIND_FORMAL,
                                           review_classify.KIND_SECURITY))

    def test_formal_and_security_are_not_ruling_as_before(self):
        for label, claim, old, new in CASES:
            kind = review_classify.classify_item_kind(claim)
            if kind in (review_classify.KIND_FORMAL, review_classify.KIND_SECURITY):
                with self.subTest(label):
                    self.assertFalse(old)
                    self.assertFalse(new)

    def test_ruling_is_ruling_as_before(self):
        claim = _ruling()
        self.assertEqual(review_classify.classify_item_kind(claim),
                         review_classify.KIND_RULING)
        self.assertTrue(task_advance._is_ruling_claim(claim))

    def test_unknown_kind_is_never_offered_to_a_step(self):
        for label, claim, _old, _new in CASES:
            if review_classify.classify_item_kind(claim) == review_classify.UNKNOWN:
                with self.subTest(label):
                    self.assertTrue(task_advance._is_ruling_claim(claim))

    def test_reader_does_not_read_purpose_itself(self):
        # The decision is the shared classifier's: a claim with a purpose key
        # that the classifier calls formal is not a ruling claim, and a plain
        # formal claim the classifier calls unknown is left out.
        with mock.patch.object(task_advance.review_classify, 'classify_item_kind',
                               return_value=review_classify.KIND_FORMAL) as kind:
            self.assertFalse(task_advance._is_ruling_claim(_ruling()))
            kind.assert_called_once()
        with mock.patch.object(task_advance.review_classify, 'classify_item_kind',
                               return_value=review_classify.KIND_SECURITY):
            self.assertFalse(task_advance._is_ruling_claim(_ruling()))
        with mock.patch.object(task_advance.review_classify, 'classify_item_kind',
                               return_value=review_classify.UNKNOWN):
            self.assertTrue(task_advance._is_ruling_claim(_formal()))
        with mock.patch.object(task_advance.review_classify, 'classify_item_kind',
                               return_value=review_classify.KIND_RULING):
            self.assertTrue(task_advance._is_ruling_claim(_formal()))

    def test_reader_does_not_change_its_input(self):
        for label, claim, _old, _new in CASES:
            if isinstance(claim, dict):
                with self.subTest(label):
                    before = dict(claim)
                    task_advance._is_ruling_claim(claim)
                    self.assertEqual(claim, before)


class DictSubclassTest(unittest.TestCase):

    def test_subclass_gives_the_plain_dict_result(self):
        for label, claim, _old, _new in CASES:
            if type(claim) is not dict:
                continue
            with self.subTest(label):
                self.assertIs(task_advance._is_ruling_claim(_ClaimDict(claim)),
                              task_advance._is_ruling_claim(dict(claim)))

    def test_subclass_ruling_claim_is_now_a_ruling_claim(self):
        # Old: `type(claim) is dict` was False for a subclass, so it was not a
        # ruling claim. New: the shared classifier result for the same content.
        self.assertTrue(task_advance._is_ruling_claim(_ClaimDict(_ruling())))
        self.assertTrue(task_advance._is_ruling_claim(
            _ClaimDict(_ruling(purpose='other'))))

    def test_subclass_formal_claim_is_still_not_a_ruling_claim(self):
        self.assertFalse(task_advance._is_ruling_claim(_ClaimDict(_formal())))
        self.assertFalse(task_advance._is_ruling_claim(
            _ClaimDict(_formal(version=91, review_kind='security'))))


class NonRulingClaimsTest(unittest.TestCase):

    def test_only_formal_and_security_claims_are_offered(self):
        formal = _formal(version=1)
        security = _formal(version=91, review_kind='security')
        ruling = _ruling(version=2)
        unknown = _formal(version=92)
        record = {'review_dispatch_claim': [
            formal, ruling, None, unknown, security, _ruling(purpose='other')]}
        offered = task_advance._non_ruling_claims(record)
        self.assertEqual(len(offered), 2)
        self.assertIs(offered[0], formal)
        self.assertIs(offered[1], security)

    def test_single_claim_field(self):
        claim = _formal()
        self.assertEqual(task_advance._non_ruling_claims(
            {'review_dispatch_claim': claim}), [claim])
        self.assertEqual(task_advance._non_ruling_claims(
            {'review_dispatch_claim': _formal(version=91)}), [])
        self.assertEqual(task_advance._non_ruling_claims(
            {'review_dispatch_claim': _ruling()}), [])

    def test_head_review_claim_skips_an_unknown_claim(self):
        # Visible change: on main the unkinded version 91 claim had no purpose
        # key and was the highest version at the head; now it is not offered.
        older = _formal(version=1)
        record = {'review_dispatch_claim': [older, _formal(version=91)]}
        self.assertIs(task_advance._head_review_claim(record, 7, HEAD), older)

    def test_head_review_claim_with_only_unknown_claims_is_none(self):
        record = {'review_dispatch_claim': [_formal(version=91),
                                            _formal(review_kind='other')]}
        self.assertIsNone(task_advance._head_review_claim(record, 7, HEAD))

    def test_pr_number_skips_a_trailing_non_dict_claim(self):
        # Visible change: on main a trailing non-dict claim gave None; it is
        # now left out, so the last formal claim names the PR.
        record = {'review_dispatch_claim': [_formal(pr=11, head_sha=OTHER_HEAD),
                                            'claim']}
        self.assertEqual(task_advance._pr_number(record, None), 11)

    def test_merge_side_reads_still_see_every_claim(self):
        # _claims is not filtered: the merge-side readers keep their veto.
        unknown = _formal(version=91)
        record = {'review_dispatch_claim': [_formal(version=1), unknown]}
        self.assertIn(unknown, task_advance._claims(record))


if __name__ == '__main__':
    unittest.main()
