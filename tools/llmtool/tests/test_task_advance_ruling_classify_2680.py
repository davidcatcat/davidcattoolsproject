"""#2680: task_advance._is_ruling_claim takes its decision from review_classify.

The ruling-claim predicate decides, for the one claim it is given, whether the
claim is left out of the claims a step may choose from (``_non_ruling_claims``).
The kind comes from ``review_classify.classify_item_kind`` and, for a claim it
answers ``unknown`` for, the ruling marker from ``review_classify.has_ruling_marker``.

Each row holds the old result (main: ``type(claim) is dict and 'purpose' in
claim``) and the new result, written out here. Every claim is a synthetic plain
value: no real Task, hash or credential-shaped string.
"""

import unittest
from unittest import mock

from llmtool import review_classify, task_advance


HEAD = 'ab' * 20
TEXT_HASH = '0123456789abcdef' * 4


class _ClaimDict(dict):
    """A dict subclass; stored records always decode to plain dicts."""


def _ruling(**changes):
    item = {'purpose': 'dispute_ruling', 'pr': 7, 'head_sha': HEAD,
            'reviewer': 'claude-reviewer', 'version': 1, 'state': 'CLAIMED',
            'dispute': {'pr': 7, 'finding_id': 'F1', 'head_sha': HEAD,
                        'review_version': 1, 'dispute_text_sha256': TEXT_HASH}}
    item.update(changes)
    return item


def _review(**changes):
    """A review claim; ``version=None`` leaves the version key out."""
    item = {'pr': 7, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED'}
    item.update(changes)
    if 'version' in changes and changes['version'] is None:
        del item['version']
    return item


# (case, claim, kind review_classify gives, new result, old result)
ROWS = (
    # A ruling claim is one, as before.
    ('stored ruling', _ruling(), 'ruling', True, True),
    ('stored ruling, security space', _ruling(version=95), 'ruling', True, True),
    # Formal and security claims are not ruling claims, as before.
    ('unkinded version 1', _review(), 'formal', False, False),
    ('unkinded version 90', _review(version=90), 'formal', False, False),
    ('formal key', _review(review_kind='formal'), 'formal', False, False),
    ('security key', _review(version=91, review_kind='security'), 'security', False, False),
    # Unknown with the ruling marker: left out, as before.
    ('purpose other value', _review(purpose='future_purpose'), 'unknown', True, True),
    ('purpose None', _review(purpose=None), 'unknown', True, True),
    ('ruling without dispute', {k: v for k, v in _ruling().items() if k != 'dispute'},
     'unknown', True, True),
    ('ruling with a review_kind key', _ruling(review_kind='formal'), 'unknown', True, True),
    ('ruling with an unknown reviewer', _ruling(reviewer='other'), 'unknown', True, True),
    ('ruling with a non-int version', _ruling(version='1'), 'unknown', True, True),
    # Unknown without the marker: passes through, as before (the readers that
    # choose from these claims see it and stop on it).
    ('version missing', _review(version=None), 'unknown', False, False),
    ('version str', _review(version='2'), 'unknown', False, False),
    ('version float', _review(version=2.0), 'unknown', False, False),
    ('version bool', _review(version=True), 'unknown', False, False),
    ('version list', _review(version=[2]), 'unknown', False, False),
    ('unkinded version 95', _review(version=95), 'unknown', False, False),
    ('review_kind other', _review(review_kind='other'), 'unknown', False, False),
    ('empty dict', {}, 'unknown', False, False),
    # Not a dict: unknown, no marker, as before.
    ('None', None, 'unknown', False, False),
    ('list', ['purpose'], 'unknown', False, False),
    ('str', 'purpose', 'unknown', False, False),
)


def _record(claims):
    return {'review_dispatch_claim': list(claims)}


class RulingPredicateTableTest(unittest.TestCase):
    def test_every_row(self):
        for case, claim, kind, new, _old in ROWS:
            with self.subTest(case=case):
                self.assertEqual(review_classify.classify_item_kind(claim), kind)
                self.assertIs(task_advance._is_ruling_claim(claim), new)

    def test_no_plain_value_changes_its_result(self):
        for case, claim, _kind, new, old in ROWS:
            with self.subTest(case=case):
                self.assertIs(new, old)

    def test_rows_cover_every_kind_with_and_without_the_marker(self):
        seen = {(kind, review_classify.has_ruling_marker(claim))
                for _case, claim, kind, _new, _old in ROWS}
        self.assertEqual(seen, {('ruling', True), ('formal', False), ('security', False),
                                ('unknown', True), ('unknown', False)})

    def test_the_claim_is_not_changed(self):
        for case, claim, _kind, _new, _old in ROWS:
            if not isinstance(claim, dict):
                continue
            with self.subTest(case=case):
                before = dict(claim)
                task_advance._is_ruling_claim(claim)
                self.assertEqual(claim, before)


class DictSubclassTest(unittest.TestCase):
    """A dict subclass gives the result the same content gives as a plain dict."""

    def test_a_subclass_gives_the_plain_dict_result(self):
        for case, claim, _kind, new, _old in ROWS:
            if type(claim) is not dict:
                continue
            with self.subTest(case=case):
                self.assertIs(task_advance._is_ruling_claim(_ClaimDict(claim)), new)

    def test_visible_change_for_a_subclass_with_a_purpose_key(self):
        # Old: not a ruling claim (exactly a dict was required), so it passed
        # through. New: left out, as the same content as a plain dict is.
        for claim in (_ruling(), _review(purpose='future_purpose')):
            with self.subTest(claim=claim.get('purpose')):
                wrapped = _ClaimDict(claim)
                self.assertIs(task_advance._is_ruling_claim(wrapped), True)
                self.assertEqual(task_advance._non_ruling_claims(_record([wrapped])), [])

    def test_a_subclass_without_a_purpose_key_keeps_the_old_result(self):
        wrapped = _ClaimDict(_review())
        self.assertIs(task_advance._is_ruling_claim(wrapped), False)
        self.assertEqual(task_advance._non_ruling_claims(_record([wrapped])), [wrapped])


class DecisionComesFromReviewClassifyTest(unittest.TestCase):
    def test_the_kind_decides(self):
        claim = _review()
        with mock.patch.object(review_classify, 'classify_item_kind',
                               return_value=review_classify.KIND_RULING) as kind:
            self.assertIs(task_advance._is_ruling_claim(claim), True)
        kind.assert_called_once_with(claim)
        ruling = _ruling()
        with mock.patch.object(review_classify, 'classify_item_kind',
                               return_value=review_classify.KIND_FORMAL):
            self.assertIs(task_advance._is_ruling_claim(ruling), False)

    def test_the_marker_decides_only_for_an_unknown_kind(self):
        claim = _review(version=None)
        with mock.patch.object(review_classify, 'has_ruling_marker',
                               return_value=True) as marker:
            self.assertIs(task_advance._is_ruling_claim(claim), True)
            marker.assert_called_once_with(claim)
            marker.reset_mock()
            self.assertIs(task_advance._is_ruling_claim(_review()), False)
            marker.assert_not_called()
        with mock.patch.object(review_classify, 'has_ruling_marker',
                               return_value=False):
            self.assertIs(task_advance._is_ruling_claim(_review(purpose='x')), False)


class NonRulingClaimsTest(unittest.TestCase):
    def test_ruling_and_marked_unknown_claims_are_left_out(self):
        formal = _review(version=2)
        security = _review(version=91, review_kind='security')
        claims = [_ruling(), formal, _review(purpose='future_purpose'), security]
        self.assertEqual(task_advance._non_ruling_claims(_record(claims)),
                         [formal, security])

    def test_an_unknown_claim_without_the_marker_stays_beside_the_others(self):
        # #3419: a claim without a readable integer version stays, so the step
        # reader sees it and stops on it (REVIEW_CLAIMS_AMBIGUOUS) instead of
        # the claim beside it deciding alone.
        for bad in (None, '2', 2.0, True, [2]):
            with self.subTest(version=bad):
                unknown = _review(version=bad)
                completed = _review(version=2)
                self.assertEqual(
                    task_advance._non_ruling_claims(_record([unknown, completed])),
                    [unknown, completed])

    def test_a_single_dict_claim_is_read_as_one_claim(self):
        ruling = _ruling()
        self.assertEqual(task_advance._non_ruling_claims(
            {'review_dispatch_claim': ruling}), [])
        formal = _review()
        self.assertEqual(task_advance._non_ruling_claims(
            {'review_dispatch_claim': formal}), [formal])


if __name__ == '__main__':
    unittest.main()
