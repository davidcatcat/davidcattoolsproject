"""#2680: the active PM inbox review readers classify through review_classify.

``active_pm_inbox._review_digest`` and ``active_pm_inbox._higher_formal_claim``
take every claim kind and version from ``llmtool.review_classify``. For a claim
it recognises (kind formal, security or ruling, with a version it returns) both
readers behave as before. For a claim it answers ``unknown`` for, neither
builds a result from that claim's kind or version.

Each case below shows the old result (a frozen copy of the reader at the
source commit, ``_old_*``) and the new result side by side. The visible
changes are:

* ``_review_digest``: a claim of unknown kind or version hashes the constant
  ``unknown`` in place of its version, so its terminal event ID differs from
  the old one. The event is still raised.
* ``_higher_formal_claim``: a claim with an unknown version has no higher
  claim (old: any int version could), and an other claim counts only when it
  classifies formal with a known version (old: an unkinded claim at version 91
  or above, or a formal one above 9999, counted). In ``_terminal_bindings``
  such an UNKNOWN claim now raises its terminal event where it was suppressed.

The test uses no store, network, subprocess or credential-shaped string.
"""

import hashlib
import unittest

from llmtool import active_pm_inbox, review_classify


TASK = '0' * 31 + '1'
RUN = '0' * 31 + '2'
HEAD = '1' * 40
OTHER_HEAD = '2' * 40
DISPUTE_TEXT_DIGEST = hashlib.sha256(b'synthetic dispute text').hexdigest()


def _record(*claims):
    return {'task_id': TASK, 'run_id': RUN, 'review_dispatch_claim': list(claims)}


def _formal(version, state='UNKNOWN', head=HEAD, **extra):
    claim = {'state': state, 'pr': 7, 'head_sha': head, 'version': version,
             'reviewer_task': 'r' * 32}
    claim.update(extra)
    return claim


def _ruling(version, state='UNKNOWN', purpose='dispute_ruling'):
    return {'state': state, 'pr': 7, 'head_sha': HEAD, 'version': version,
            'purpose': purpose, 'reviewer': 'codex-reviewer',
            'dispute': {'pr': 7, 'finding_id': 'F1', 'head_sha': HEAD,
                        'review_version': 1,
                        'dispute_text_sha256': DISPUTE_TEXT_DIGEST}}


# Frozen copies of the two readers at the source commit, for the old column.
def _old_review_digest(record, claim):
    return active_pm_inbox._identity(
        active_pm_inbox._REVIEW_UNKNOWN_DOMAIN, record['task_id'], claim.get('pr'),
        claim.get('version'), claim.get('head_sha'), claim.get('reviewer_task') or '')


def _old_higher_formal_claim(record, claim):
    version = claim.get('version')
    return type(version) is int and any(
        'purpose' not in other and other.get('review_kind', 'formal') == 'formal' and
        other.get('pr') == claim.get('pr') and
        other.get('head_sha') == claim.get('head_sha') and
        type(other.get('version')) is int and other['version'] > version
        for other in active_pm_inbox._review_claims(record))


class ReviewDigestTests(unittest.TestCase):
    RECOGNISED = (
        ('unkinded formal v3', _formal(3)),
        ('explicit formal v95', _formal(95, review_kind='formal')),
        ('security v91', _formal(91, review_kind='security')),
        ('stored ruling v2', _ruling(2)),
    )
    UNKNOWN = (
        ('unkinded v95', _formal(95)),
        ('missing version', {k: v for k, v in _formal(1).items() if k != 'version'}),
        ('unkinded v0', _formal(0)),
        ('formal v10000', _formal(10000, review_kind='formal')),
        ('other purpose v2', _ruling(2, purpose='other')),
        ('unknown review_kind v2', _formal(2, review_kind='other')),
    )

    def test_recognised_claim_digest_is_unchanged(self):
        for name, claim in self.RECOGNISED:
            with self.subTest(name):
                self.assertNotEqual(review_classify.classify_item_kind(claim),
                                    review_classify.UNKNOWN)
                record = _record(claim)
                self.assertEqual(active_pm_inbox._review_digest(record, claim),
                                 _old_review_digest(record, claim))

    def test_unknown_claim_digest_uses_no_version_of_its_own(self):
        for name, claim in self.UNKNOWN:
            with self.subTest(name):
                self.assertEqual(review_classify.classify_item_version(claim),
                                 review_classify.UNKNOWN)
                record = _record(claim)
                new = active_pm_inbox._review_digest(record, claim)
                # Old: the raw version was hashed. New: the constant unknown.
                self.assertNotEqual(new, _old_review_digest(record, claim))
                self.assertEqual(new, active_pm_inbox._identity(
                    active_pm_inbox._REVIEW_UNKNOWN_DOMAIN, TASK, 7,
                    review_classify.UNKNOWN, claim.get('head_sha'),
                    claim.get('reviewer_task') or ''))

    def test_unknown_claims_that_differ_only_in_version_share_a_digest(self):
        first, second = _formal(95), _formal(96)
        record = _record(first, second)
        self.assertNotEqual(_old_review_digest(record, first),
                            _old_review_digest(record, second))
        self.assertEqual(active_pm_inbox._review_digest(record, first),
                         active_pm_inbox._review_digest(record, second))


class HigherFormalClaimTests(unittest.TestCase):
    # (name, claim, others, old result, new result)
    CASES = (
        # Recognised: same as before.
        ('formal v1, formal v2', _formal(1), (_formal(2),), True, True),
        ('formal v1, formal v2 on another head', _formal(1),
         (_formal(2, head=OTHER_HEAD),), False, False),
        ('formal v2, formal v1', _formal(2), (_formal(1),), False, False),
        ('formal v1, security v92', _formal(1),
         (_formal(92, review_kind='security'),), False, False),
        ('formal v1, ruling v5', _formal(1), (_ruling(5),), False, False),
        ('ruling v1, formal v2', _ruling(1), (_formal(2),), True, True),
        ('formal v1, explicit formal v100', _formal(1),
         (_formal(100, review_kind='formal'),), True, True),
        ('formal v1, other purpose v5', _formal(1),
         (_ruling(5, purpose='other'),), False, False),
        # Unknown: no result is built from the unknown claim.
        ('formal v1, unkinded v95', _formal(1), (_formal(95),), True, False),
        ('unkinded v95, explicit formal v96', _formal(95),
         (_formal(96, review_kind='formal'),), True, False),
        ('unkinded v0, formal v1', _formal(0), (_formal(1),), True, False),
        ('formal v1, formal v10000', _formal(1),
         (_formal(10000, review_kind='formal'),), True, False),
        ('other purpose v1, formal v2', _ruling(1, purpose='other'),
         (_formal(2),), True, False),
    )

    def test_old_and_new_results(self):
        for name, claim, others, old, new in self.CASES:
            with self.subTest(name):
                record = _record(claim, *others)
                self.assertIs(_old_higher_formal_claim(record, claim), old)
                self.assertIs(active_pm_inbox._higher_formal_claim(record, claim), new)


class TerminalEventTests(unittest.TestCase):
    """The visible effect on the terminal events of UNKNOWN review claims."""

    def bindings(self, record):
        return active_pm_inbox._terminal_bindings(record, set())

    def event(self, record, claim):
        digest = active_pm_inbox._review_digest(record, claim)
        return {'event_id': digest[:32], 'source': 'HOST_WORKER',
                'session_id': 'review-unknown:' + digest[:32]}

    def test_recognised_unknown_claim_with_higher_formal_claim_raises_no_event(self):
        claim = _formal(1)
        record = _record(claim, _formal(2, state='COMPLETED'))
        self.assertEqual(self.bindings(record), [])

    def test_recognised_unknown_claim_raises_the_old_event(self):
        claim = _formal(1)
        record = _record(claim)
        bindings = self.bindings(record)
        self.assertEqual(len(bindings), 1)
        self.assertEqual(bindings[0]['payload_sha256'], _old_review_digest(record, claim))
        self.assertEqual(bindings[0]['source_sha'], HEAD)

    def test_unknown_newer_claim_no_longer_suppresses_the_event(self):
        claim = _formal(1)
        newer = _formal(95, state='COMPLETED')
        record = _record(claim, newer)
        # Old: the unkinded v95 claim counted as a higher formal claim, so no
        # event was raised. New: it is unknown and does not count.
        self.assertTrue(_old_higher_formal_claim(record, claim))
        bindings = self.bindings(record)
        self.assertEqual([b['payload_sha256'] for b in bindings],
                         [_old_review_digest(record, claim)])

    def test_unknown_claim_still_raises_its_event(self):
        claim = _formal(95)
        record = _record(claim, _formal(96, state='COMPLETED', review_kind='formal'))
        # Old: suppressed by the higher formal claim. New: raised, with the
        # digest built from the constant unknown.
        self.assertTrue(_old_higher_formal_claim(record, claim))
        bindings = self.bindings(record)
        self.assertEqual([b['payload_sha256'] for b in bindings],
                         [active_pm_inbox._review_digest(record, claim)])

    def test_answered_for_recognised_claim_is_unchanged(self):
        claim = _formal(1)
        record = _record(claim, _formal(2, state='COMPLETED'))
        self.assertTrue(active_pm_inbox._terminal_event_answered(
            record, self.event(record, claim), set()))
        settled = dict(claim, state='DISPATCHED')
        record = _record(settled)
        self.assertTrue(active_pm_inbox._terminal_event_answered(
            record, self.event(record, settled), set()))

    def test_unknown_claim_event_is_not_answered_by_a_higher_claim(self):
        claim = _formal(95)
        record = _record(claim, _formal(96, state='COMPLETED', review_kind='formal'))
        self.assertFalse(active_pm_inbox._terminal_event_answered(
            record, self.event(record, claim), set()))

    def test_unknown_claim_event_is_answered_by_its_state(self):
        claim = _formal(95, state='COMPLETED')
        record = _record(claim)
        self.assertTrue(active_pm_inbox._terminal_event_answered(
            record, self.event(record, claim), set()))

    def test_two_unknown_claims_sharing_a_digest_are_never_answered(self):
        first, second = _formal(95, state='COMPLETED'), _formal(96, state='COMPLETED')
        record = _record(first, second)
        self.assertFalse(active_pm_inbox._terminal_event_answered(
            record, self.event(record, first), set()))


if __name__ == '__main__':
    unittest.main()
