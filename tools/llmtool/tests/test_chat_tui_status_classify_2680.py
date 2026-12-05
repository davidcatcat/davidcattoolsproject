"""#2680 slice: chat_tui_status review readers classify through review_classify.

This migrates the two readers that section 11 of
docs/design/review-reader-inventory-2680.md still listed for chat_tui_status:
the formal-claim reader ``_formal_claim`` and the repairing reader ``_repairing``.
Each reader is shown in both directions:

* a claim review_classify recognises (kind ``formal``, ``security`` or
  ``ruling``, with a version it returns) behaves as before; and
* a claim it answers ``unknown`` for builds no result from that claim's kind,
  version or word.

A dictionary-subclass claim now gives the shared classifier's result for the
same content as a plain dictionary; where the old shape check skipped such a
claim, the new result is pinned here. All shapes are synthetic; no store,
runtime, provider or network is used.
"""

import unittest

from llmtool import chat_tui_status, review_classify


HEAD = 'ab' * 20
TEXT_HASH = '0123456789abcdef' * 4
PR = 7


def _dispute(**changes):
    dispute = {'pr': PR, 'finding_id': 'F1', 'head_sha': HEAD,
               'review_version': 1, 'dispute_text_sha256': TEXT_HASH}
    dispute.update(changes)
    return dispute


def _ruling(version=2, **changes):
    ruling = {'purpose': 'dispute_ruling', 'reviewer': 'claude-reviewer',
              'pr': PR, 'version': version, 'head_sha': HEAD,
              'dispute': _dispute()}
    ruling.update(changes)
    return ruling


def _formal(version=1, **changes):
    claim = {'review_kind': 'formal', 'version': version, 'pr': PR,
             'head_sha': HEAD, 'state': 'COMPLETED'}
    claim.update(changes)
    return claim


def _security(version=91, **changes):
    claim = {'review_kind': 'security', 'version': version, 'pr': PR,
             'head_sha': HEAD, 'state': 'COMPLETED'}
    claim.update(changes)
    return claim


def _repair(version=1, state='CLAIMED'):
    return {'version': version, 'state': state, 'pr': PR, 'head_sha': HEAD}


def _record(*claims, repair_version=1, repair_state='CLAIMED'):
    record = {'review_repair_claims': [_repair(repair_version, repair_state)]}
    if claims:
        record['review_dispatch_claim'] = list(claims)
    return record


class _ClaimDict(dict):
    """A claim that is a dictionary subclass with plain-dictionary content."""


class SyntheticShapeTests(unittest.TestCase):
    def test_the_fixtures_are_the_recognised_and_unknown_shapes_claimed(self):
        self.assertEqual(review_classify.classify_item_kind(_formal()), 'formal')
        self.assertEqual(review_classify.classify_item_kind(_security()), 'security')
        self.assertEqual(review_classify.classify_item_kind(_ruling()), 'ruling')
        self.assertEqual(review_classify.classify_item_kind({'version': 91}), 'unknown')
        self.assertEqual(review_classify.classify_item_version(_formal(version=2)), 2)
        self.assertEqual(review_classify.classify_item_version({'version': 91}), 'unknown')


class FormalClaimReaderTests(unittest.TestCase):
    def test_recognised_formal_claim_is_returned(self):
        claim = _formal()
        self.assertIs(chat_tui_status._formal_claim([claim]), claim)
        self.assertIs(chat_tui_status._formal_claim(claim), claim)

    def test_recognised_security_claim_is_returned_as_before(self):
        claim = _security(version=95)
        self.assertIs(chat_tui_status._formal_claim([claim]), claim)

    def test_recognised_ruling_claim_is_not_a_formal_claim(self):
        self.assertIsNone(chat_tui_status._formal_claim([_ruling()]))

    def test_last_recognised_claim_is_chosen(self):
        first, second = _formal(version=1), _security(version=92)
        self.assertIs(chat_tui_status._formal_claim([first, second]), second)

    def test_a_ruling_after_a_formal_claim_does_not_replace_it(self):
        claim = _formal()
        self.assertIs(chat_tui_status._formal_claim([claim, _ruling()]), claim)

    def test_unknown_kind_builds_no_claim(self):
        # Old behaviour returned these claims as formal; they now build nothing.
        self.assertIsNone(chat_tui_status._formal_claim([{'version': 91}]))
        self.assertIsNone(chat_tui_status._formal_claim(
            [{'review_kind': 'other', 'version': 1}]))

    def test_unknown_purpose_builds_no_claim(self):
        self.assertIsNone(chat_tui_status._formal_claim(
            [{'purpose': 'future_purpose', 'version': 1}]))

    def test_broken_ruling_shape_builds_no_claim(self):
        self.assertIsNone(chat_tui_status._formal_claim(
            [_ruling(reviewer='other-reviewer')]))

    def test_unknown_version_builds_no_claim(self):
        # A recognised kind with a version classify_item_version does not return.
        self.assertIsNone(chat_tui_status._formal_claim([{'review_kind': 'formal'}]))
        self.assertIsNone(chat_tui_status._formal_claim(
            [{'review_kind': 'formal', 'version': 0}]))

    def test_unknown_claim_after_a_formal_claim_does_not_replace_it(self):
        claim = _formal()
        self.assertIs(chat_tui_status._formal_claim([claim, {'version': 91}]), claim)

    def test_none_and_a_single_non_dict_yield_none(self):
        self.assertIsNone(chat_tui_status._formal_claim(None))
        self.assertIsNone(chat_tui_status._formal_claim('not a claim'))

    def test_dict_subclass_gives_the_plain_dictionary_result(self):
        # Old shape check gave None for a dict-subclass claim; it now gives the
        # recognised claim, as it does for the same content as a plain dict.
        plain = _formal()
        subclass = _ClaimDict(plain)
        self.assertIs(chat_tui_status._formal_claim([plain]), plain)
        self.assertIs(chat_tui_status._formal_claim([subclass]), subclass)

    def test_dict_subclass_unknown_claim_still_builds_no_claim(self):
        self.assertIsNone(chat_tui_status._formal_claim(
            [_ClaimDict({'version': 91})]))


class RepairingReaderTests(unittest.TestCase):
    def test_no_review_claim_returns_the_repair(self):
        record = _record()
        self.assertIs(chat_tui_status._repairing(record),
                      record['review_repair_claims'][0])

    def test_newer_recognised_formal_claim_clears_repairing(self):
        self.assertIsNone(chat_tui_status._repairing(_record(_formal(version=2))))

    def test_newer_recognised_security_claim_clears_repairing(self):
        self.assertIsNone(chat_tui_status._repairing(_record(_security(version=92))))

    def test_same_version_formal_claim_does_not_clear(self):
        record = _record(_formal(version=1))
        self.assertIs(chat_tui_status._repairing(record),
                      record['review_repair_claims'][0])

    def test_newer_ruling_claim_does_not_clear(self):
        record = _record(_ruling(version=2))
        self.assertIs(chat_tui_status._repairing(record),
                      record['review_repair_claims'][0])

    def test_unknown_kind_claim_does_not_clear(self):
        # Old behaviour counted an unkinded version 91 claim as newer (None);
        # it now builds no result and the repair stays.
        record = _record({'version': 91})
        self.assertIs(chat_tui_status._repairing(record),
                      record['review_repair_claims'][0])
        record = _record({'review_kind': 'other', 'version': 2})
        self.assertIs(chat_tui_status._repairing(record),
                      record['review_repair_claims'][0])

    def test_unknown_purpose_claim_does_not_clear(self):
        record = _record({'purpose': 'future_purpose', 'version': 2})
        self.assertIs(chat_tui_status._repairing(record),
                      record['review_repair_claims'][0])

    def test_formal_claim_with_unknown_version_does_not_clear(self):
        record = _record({'review_kind': 'formal', 'version': 0})
        self.assertIs(chat_tui_status._repairing(record),
                      record['review_repair_claims'][0])

    def test_unknown_repair_version_clears_nothing(self):
        # Old behaviour compared the repair claim's int 0 version and returned
        # None for the formal version 1 claim; it now builds no repair version
        # and clears nothing.
        record = _record(_formal(version=1), repair_version=0)
        self.assertIs(chat_tui_status._repairing(record),
                      record['review_repair_claims'][0])

    def test_dict_subclass_review_claim_gives_the_plain_dictionary_result(self):
        # Old shape check skipped a dict-subclass review claim (repair returned);
        # it now gives None, as it does for the same content as a plain dict.
        plain = _record(_formal(version=2))
        subclass = _record(_ClaimDict(_formal(version=2)))
        self.assertIsNone(chat_tui_status._repairing(plain))
        self.assertIsNone(chat_tui_status._repairing(subclass))

    def test_dict_subclass_unknown_claim_builds_no_result(self):
        record = _record(_ClaimDict({'version': 91}))
        self.assertIs(chat_tui_status._repairing(record),
                      record['review_repair_claims'][0])


if __name__ == '__main__':
    unittest.main()
