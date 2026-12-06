"""#2680: ``task_advance._is_ruling_claim`` classifies through ``review_classify``.

Covers formal, security, ruling, unknown and dictionary-subclass claims, and
verifies that unknown claims stay excluded (fail-closed) from
``_non_ruling_claims``, ``_head_review_claim`` and ``decide``. Every value here
is a synthetic placeholder (Owner #763 A).
"""

import unittest
from unittest.mock import patch

from llmtool import review_classify, task_advance


PR = 17
HEAD = 'ab' * 20
TEXT_HASH = '0123456789abcdef' * 4


class _StrSubclass(str):
    pass


class _DictSubclass(dict):
    pass


def _ruling_claim(**changes):
    claim = {
        'purpose': 'dispute_ruling',
        'reviewer': 'claude-reviewer',
        'pr': PR,
        'version': 2,
        'head_sha': HEAD,
        'dispute': {
            'pr': PR,
            'finding_id': 'F1',
            'head_sha': HEAD,
            'review_version': 1,
            'dispute_text_sha256': TEXT_HASH,
        },
    }
    claim.update(changes)
    return claim


def _record(claims):
    return {
        'task_id': '0' * 32,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'published_pr': {'pr': PR, 'head_sha': HEAD},
        'review_dispatch_claim': list(claims),
        'completion': {
            'state': 'PM_EVIDENCE_READY',
            'evidence': {'review_pr_ci': {}, 'result': {'result_head': HEAD}},
        },
    }


def _snapshots():
    d6 = {
        'result_head': HEAD,
        'recorded_result_head': HEAD,
        'dirty': False,
        'state': 'CLEAN',
    }
    pr = {'number': PR, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False}
    return d6, pr


class IsRulingClaimClassifyTests(unittest.TestCase):
    def test_formal_and_security_claims_are_not_ruling_claims(self):
        for claim in (
            {'review_kind': 'formal', 'version': 1},
            {'review_kind': 'formal', 'version': 95},
            {'review_kind': 'formal'},
            {'version': 1},
            {'version': 90},
            {'review_kind': 'security', 'version': 91},
            {'review_kind': 'security', 'version': 1},
            {'review_kind': 'security'},
        ):
            with self.subTest(claim=claim):
                self.assertFalse(task_advance._is_ruling_claim(claim))

    def test_valid_ruling_claim_is_ruling(self):
        self.assertTrue(task_advance._is_ruling_claim(_ruling_claim()))

    def test_unknown_claims_are_excluded_fail_closed(self):
        broken_dispute = _ruling_claim()
        broken_dispute['dispute'] = dict(broken_dispute['dispute'], finding_id='bad')
        for claim in (
            {'purpose': 'other', 'version': 1},
            {'purpose': 'dispute_ruling', 'version': 1},
            _ruling_claim(reviewer='unknown-reviewer'),
            _ruling_claim(pr=0),
            _ruling_claim(version=True),
            _ruling_claim(review_kind='formal'),
            broken_dispute,
            {'version': 91},
            {'version': 99},
            {},
            {'version': None},
            {'version': True},
            {'version': False},
            {'version': '1'},
            {'review_kind': 'other', 'version': 1},
            {'review_kind': _StrSubclass('formal'), 'version': 1},
            {'review_kind': _StrSubclass('security'), 'version': 91},
            None,
            'not-a-dict',
            123,
            [],
        ):
            with self.subTest(claim=claim):
                self.assertEqual(
                    review_classify.classify_item_kind(claim),
                    review_classify.UNKNOWN,
                )
                self.assertTrue(task_advance._is_ruling_claim(claim))

    def test_dictionary_subclass_matches_plain_dictionary(self):
        for plain, expected in (
            ({'version': 1}, False),
            ({'review_kind': 'formal', 'version': 1}, False),
            ({'review_kind': 'security', 'version': 91}, False),
            (_ruling_claim(), True),
            ({'version': 91}, True),
            ({'review_kind': 'other', 'version': 1}, True),
            ({'purpose': 'other', 'version': 1}, True),
        ):
            sub = _DictSubclass(plain)
            with self.subTest(plain=plain):
                self.assertEqual(task_advance._is_ruling_claim(plain), expected)
                self.assertEqual(task_advance._is_ruling_claim(sub), expected)

    def test_delegates_to_review_classify(self):
        for kind, expected in (
            (review_classify.KIND_FORMAL, False),
            (review_classify.KIND_SECURITY, False),
            (review_classify.KIND_RULING, True),
            (review_classify.UNKNOWN, True),
        ):
            with self.subTest(kind=kind):
                with patch.object(
                    review_classify, 'classify_item_kind', return_value=kind
                ) as mocked:
                    self.assertEqual(task_advance._is_ruling_claim({'x': 1}), expected)
                    mocked.assert_called_once_with({'x': 1})


class NonRulingClaimsAndStepSelectionTests(unittest.TestCase):
    def test_non_ruling_claims_excludes_ruling_and_unknown_claims(self):
        formal = {'pr': PR, 'head_sha': HEAD, 'version': 1, 'review_kind': 'formal'}
        security = {'pr': PR, 'head_sha': HEAD, 'version': 91, 'review_kind': 'security'}
        ruling = _ruling_claim(version=2)
        unkinded_91 = {'pr': PR, 'head_sha': HEAD, 'version': 91}
        bad_kind = {'pr': PR, 'head_sha': HEAD, 'version': 3, 'review_kind': 'other'}
        other_purpose = {'pr': PR, 'head_sha': HEAD, 'version': 4, 'purpose': 'other'}
        record = _record([formal, ruling, unkinded_91, bad_kind, other_purpose, security])
        self.assertEqual(task_advance._non_ruling_claims(record), [formal, security])

    def test_head_review_claim_and_decide_never_pick_unknown_claim(self):
        formal_v1 = {
            'pr': PR, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
            'review_kind': 'formal',
        }
        unknown_v2 = {
            'pr': PR, 'head_sha': HEAD, 'version': 2, 'state': 'CLAIMED',
            'review_kind': 'other',
        }
        unkinded_v91 = {
            'pr': PR, 'head_sha': HEAD, 'version': 91, 'state': 'UNKNOWN',
        }
        d6, pr = _snapshots()

        # Unknown claims alone never enter the step's candidate set.
        only_unknown = _record([unknown_v2, unkinded_v91])
        self.assertIsNone(task_advance._head_review_claim(only_unknown, PR, HEAD))
        self.assertEqual(
            task_advance.decide(only_unknown, d6, pr, {'events': [], 'repair_claims': []},
                                docs_only=True),
            'DISPATCH_REVIEW',
        )

        # Higher-version unknown claims do not shadow a recognised formal claim.
        mixed = _record([formal_v1, unknown_v2, unkinded_v91])
        self.assertIs(task_advance._head_review_claim(mixed, PR, HEAD), formal_v1)
        related = {
            'events': [{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                        'outcome': 'REVIEW_PASS'}],
            'repair_claims': [],
        }
        self.assertEqual(
            task_advance.decide(mixed, d6, pr, related, docs_only=True),
            'READY_FOR_INTEGRATION',
        )


if __name__ == '__main__':
    unittest.main()
