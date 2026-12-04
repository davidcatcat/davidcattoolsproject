"""#2680: the chat_tui_status readers take kind and version from review_classify.

``chat_tui_status._formal_claim`` (and its callers ``reviewer`` and
``background_items``) and ``chat_tui_status._repairing`` (and its caller
``stage``) no longer read a claim's purpose, kind or version themselves. For a
claim review_classify recognises (formal, security or ruling, with a version it
returns) each reader behaves as before; for a claim review_classify answers
unknown for, the reader builds no result from it. Each case that changed names
the old result in its docstring.

Plain in-memory records only: placeholder IDs and a placeholder digest, no
store, no runtime, no network, no credential-shaped string.
"""

import unittest

from llmtool import chat_tui_status, review_classify
from llmtool.chat_tui_task import NOT_AVAILABLE

PR = 42
HEAD = 'a' * 40          # placeholder head SHA
DIGEST = 'd' * 64        # placeholder dispute text digest


def _formal(version=1, **extra):
    claim = {'pr': PR, 'head_sha': HEAD, 'version': version, 'state': 'DISPATCHED',
             'reviewer_task': 'reviewer-task-%s' % (version,),
             'claimed_at': '2026-12-01T00:00:00Z'}
    claim.update(extra)
    return claim


def _security(version=91):
    return _formal(version, review_kind='security')


def _ruling(version=2):
    return {'purpose': 'dispute_ruling', 'reviewer': 'claude-reviewer', 'pr': PR,
            'version': version, 'head_sha': HEAD, 'state': 'COMPLETED',
            'reviewer_task': 'arbiter-task', 'claimed_at': '2026-12-09T00:00:00Z',
            'dispute': {'pr': PR, 'finding_id': 'F1', 'head_sha': HEAD,
                        'review_version': 1, 'dispute_text_sha256': DIGEST}}


def _broken_ruling(version=2):
    """A purpose-carrying claim that is not the stored ruling shape (no dispute)."""
    claim = _ruling(version)
    del claim['dispute']
    return claim


def _repair(version=1, state='CLAIMED'):
    return {'executor_task': 'executor-d6', 'pr': PR, 'head_sha': HEAD,
            'version': version, 'attempt': 1, 'state': state,
            'claimed_at': '2026-12-01T12:00:00Z'}


class FixtureKindsTests(unittest.TestCase):
    """The fixtures are the kinds the tests say they are."""

    def test_fixture_kinds(self):
        kind = review_classify.classify_item_kind
        self.assertEqual(kind(_formal()), review_classify.KIND_FORMAL)
        self.assertEqual(kind(_security()), review_classify.KIND_SECURITY)
        self.assertEqual(kind(_ruling()), review_classify.KIND_RULING)
        self.assertEqual(kind(_broken_ruling()), review_classify.UNKNOWN)
        self.assertEqual(kind(_formal(91)), review_classify.UNKNOWN)
        self.assertEqual(kind(_formal(2, review_kind='other')), review_classify.UNKNOWN)
        self.assertEqual(review_classify.classify_item_version(_repair(1)), 1)
        self.assertEqual(review_classify.classify_item_version(_repair(0)),
                         review_classify.UNKNOWN)


class FormalClaimRecognisedTests(unittest.TestCase):
    """Recognised claims: the result is the same as before the migration."""

    def test_last_formal_claim_is_chosen(self):
        first, last = _formal(1), _formal(2)
        self.assertIs(chat_tui_status._formal_claim([first, last]), last)

    def test_security_claim_is_shown_as_before(self):
        claim = _security()
        self.assertIs(chat_tui_status._formal_claim([_formal(1), claim]), claim)

    def test_ruling_claim_is_dropped(self):
        formal = _formal(1)
        self.assertIs(chat_tui_status._formal_claim([formal, _ruling(2)]), formal)

    def test_only_ruling_claims_give_no_claim(self):
        self.assertIsNone(chat_tui_status._formal_claim([_ruling(2), _ruling(3)]))
        self.assertIsNone(chat_tui_status._formal_claim(_ruling(2)))

    def test_single_formal_dict_and_none(self):
        claim = _formal(1)
        self.assertIs(chat_tui_status._formal_claim(claim), claim)
        self.assertIsNone(chat_tui_status._formal_claim(None))
        self.assertIsNone(chat_tui_status._formal_claim([]))

    def test_broken_purpose_claim_is_skipped_as_before(self):
        """A claim with another purpose (unknown) is skipped, as the old reader
        skipped every purpose-carrying claim (#2087)."""
        formal = _formal(1)
        self.assertIs(chat_tui_status._formal_claim([formal, _broken_ruling(2)]), formal)
        other = dict(_ruling(2), purpose='dispute_appeal')
        self.assertIs(chat_tui_status._formal_claim([formal, other]), formal)
        self.assertIsNone(chat_tui_status._formal_claim(_broken_ruling(2)))
        self.assertIsNone(chat_tui_status._formal_claim([other]))

    def test_reviewer_text_from_recognised_claim(self):
        record = {'review_dispatch_claim': [_formal(1), _ruling(2)]}
        self.assertEqual(
            chat_tui_status.reviewer(record),
            ('task reviewer-task-1, claim DISPATCHED',
             NOT_AVAILABLE + ' (no review receipt recorded)'))


class FormalClaimUnknownTests(unittest.TestCase):
    """Claims review_classify answers unknown for: skipped, nothing built from them.

    The latest recognised formal or security claim before them is the claim;
    with none, there is no claim.
    """

    def test_unkinded_claim_at_version_91_is_skipped(self):
        """Old: the version 91 claim was shown. New: the formal claim before it;
        alone, no claim."""
        formal = _formal(1)
        self.assertIs(chat_tui_status._formal_claim([formal, _formal(91)]), formal)
        self.assertIsNone(chat_tui_status._formal_claim(_formal(91)))

    def test_unrecognised_review_kind_is_skipped(self):
        """Old: the claim with review_kind 'other' was shown. New: the formal
        claim before it; alone, no claim."""
        formal = _formal(1)
        other = _formal(2, review_kind='other')
        self.assertIs(chat_tui_status._formal_claim([formal, other]), formal)
        self.assertIsNone(chat_tui_status._formal_claim([other]))

    def test_missing_or_non_int_version_is_skipped(self):
        """Old: the claim was shown. New: the formal claim before it."""
        formal = _formal(1)
        missing = _formal(1)
        del missing['version']
        self.assertIs(chat_tui_status._formal_claim([formal, missing]), formal)
        self.assertIs(chat_tui_status._formal_claim([formal, _formal('2')]), formal)
        self.assertIs(chat_tui_status._formal_claim([formal, _formal(True)]), formal)
        self.assertIsNone(chat_tui_status._formal_claim([missing]))

    def test_formal_kind_with_version_out_of_range_is_skipped(self):
        """Old: the claim was shown. New: the formal claim before it (no version
        is returned for the out-of-range claim)."""
        formal = _formal(1)
        self.assertIs(chat_tui_status._formal_claim(
            [formal, _formal(0, review_kind='formal')]), formal)

    def test_non_dict_last_item_is_skipped(self):
        """Old: a non-dict last item gave no claim. New: the formal claim before it."""
        formal = _formal(1)
        self.assertIs(chat_tui_status._formal_claim([formal, 'x']), formal)
        self.assertIsNone(chat_tui_status._formal_claim(['x']))

    def test_reviewer_text_for_unknown_last_claim(self):
        """Old: 'task reviewer-task-91, claim DISPATCHED'.
        New: 'task reviewer-task-1, claim DISPATCHED' (the formal claim before it);
        with only the unknown claim, NOT_AVAILABLE."""
        record = {'review_dispatch_claim': [_formal(1), _formal(91)]}
        self.assertEqual(
            chat_tui_status.reviewer(record),
            ('task reviewer-task-1, claim DISPATCHED',
             NOT_AVAILABLE + ' (no review receipt recorded)'))
        alone = {'review_dispatch_claim': [_formal(91)]}
        self.assertEqual(chat_tui_status.reviewer(alone), (NOT_AVAILABLE, NOT_AVAILABLE))

    def test_background_started_at(self):
        """WAITING_REVIEW item: started_at comes only from a recognised claim.

        Old for an unknown last claim: its claimed_at. New: the claimed_at of
        the formal claim before it; with only the unknown claim, None.
        """
        base = {'task_id': 'task-1', 'updated_at': '2026-12-05T00:00:00Z',
                'developer': {'state': 'DEVELOPER_RESPONDED'},
                'completion': {'state': 'WAITING_REVIEW'}}
        later = _formal(91, claimed_at='2026-12-03T00:00:00Z')
        known = dict(base, review_dispatch_claim=[_formal(1), _ruling(2)])
        unknown = dict(base, review_dispatch_claim=[_formal(1), later])
        alone = dict(base, review_dispatch_claim=[later])
        [item] = chat_tui_status.background_items([known])
        self.assertEqual(item['state'], 'WAITING_REVIEW')
        self.assertEqual(item['started_at'], '2026-12-01T00:00:00Z')
        [item] = chat_tui_status.background_items([unknown])
        self.assertEqual(item['state'], 'WAITING_REVIEW')
        self.assertEqual(item['started_at'], '2026-12-01T00:00:00Z')
        [item] = chat_tui_status.background_items([alone])
        self.assertEqual(item['state'], 'WAITING_REVIEW')
        self.assertIsNone(item['started_at'])


def _repair_record(reviews, repair=None):
    return {'task_id': 'task-1', 'developer': {'state': 'DEVELOPER_RESPONDED'},
            'review_repair_claims': [repair if repair is not None else _repair(1)],
            'review_dispatch_claim': reviews}


class RepairingRecognisedTests(unittest.TestCase):
    """Recognised claims: the result is the same as before the migration."""

    def test_higher_formal_claim_clears_repairing(self):
        record = _repair_record([_formal(1), _formal(2)])
        self.assertIsNone(chat_tui_status._repairing(record))
        self.assertEqual(chat_tui_status.stage(record)[0], 'WAITING_EXECUTOR_EVIDENCE')

    def test_higher_security_claim_clears_repairing_as_before(self):
        self.assertIsNone(chat_tui_status._repairing(_repair_record([_security(91)])))

    def test_higher_ruling_claim_keeps_repairing(self):
        record = _repair_record([_formal(1), _ruling(2)])
        repair = chat_tui_status._repairing(record)
        self.assertEqual((repair['version'], repair['state']), (1, 'CLAIMED'))
        self.assertEqual(chat_tui_status.stage(record),
                         ('REPAIRING', 'review repair claim CLAIMED'))

    def test_same_or_lower_formal_claim_keeps_repairing(self):
        record = _repair_record([_formal(1)], _repair(1))
        self.assertIsNotNone(chat_tui_status._repairing(record))
        record = _repair_record(_formal(1), _repair(2, state='DISPATCHED'))
        self.assertEqual(chat_tui_status._repairing(record)['version'], 2)

    def test_repair_not_in_flight_is_not_repairing(self):
        record = _repair_record([], _repair(1, state='COMPLETED'))
        self.assertIsNone(chat_tui_status._repairing(record))

    def test_non_int_repair_version_keeps_repairing_as_before(self):
        record = _repair_record([_formal(2)], _repair('1'))
        self.assertIsNotNone(chat_tui_status._repairing(record))


class RepairingUnknownTests(unittest.TestCase):
    """Claims review_classify answers unknown for: no version is compared."""

    def test_unkinded_review_claim_at_version_91_does_not_clear(self):
        """Old: version 91 > 1 cleared REPAIRING (stage WAITING_EXECUTOR_EVIDENCE).
        New: the unknown claim is not compared; stage REPAIRING."""
        record = _repair_record([_formal(1), _formal(91)])
        self.assertIsNotNone(chat_tui_status._repairing(record))
        self.assertEqual(chat_tui_status.stage(record)[0], 'REPAIRING')

    def test_unrecognised_review_kind_does_not_clear(self):
        """Old: review_kind 'other' at version 2 cleared REPAIRING. New: kept."""
        record = _repair_record([_formal(2, review_kind='other')])
        self.assertIsNotNone(chat_tui_status._repairing(record))

    def test_formal_kind_with_version_out_of_range_does_not_clear(self):
        """Old: version 10000 > 1 cleared REPAIRING. New: kept (no version returned)."""
        record = _repair_record([_formal(10000, review_kind='formal')])
        self.assertIsNotNone(chat_tui_status._repairing(record))

    def test_broken_purpose_claim_does_not_clear_as_before(self):
        self.assertIsNotNone(chat_tui_status._repairing(_repair_record([_broken_ruling(5)])))

    def test_unknown_repair_version_is_compared_with_nothing(self):
        """Repair version 0 or 91: review_classify returns no version.

        Old: compared, so a formal claim at version 1 (or 92 security) cleared
        REPAIRING. New: the repair claim is kept.
        """
        record = _repair_record([_formal(1)], _repair(0))
        self.assertIsNotNone(chat_tui_status._repairing(record))
        record = _repair_record([_security(92)], _repair(91))
        self.assertIsNotNone(chat_tui_status._repairing(record))


if __name__ == '__main__':
    unittest.main()
