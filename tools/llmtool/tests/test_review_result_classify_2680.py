"""#2680: review_result.diagnosis_review_body and _comment_result_text classify
through review_classify.

Both readers take every claim kind, version and stored verdict word from
review_classify. For a claim it recognises (formal, security or ruling with a
version it returns) a reader behaves as before. A claim it answers unknown for
is skipped by itself: it never changes the result built from the other,
recognised claims.

Visible changes (old result -> new result), each covered below:

diagnosis_review_body
- C1: a claim of unknown kind that the old ``review_kind`` read as formal (a
  ``purpose`` other than a stored ruling with no ``review_kind``, a ``purpose``
  with ``review_kind`` formal, an unkinded claim with a missing, bool or
  non-int version, a ``review_kind`` that is a str subclass): old, it was a
  candidate (its FAIL text was returned, or as the newest claim it hid an older
  formal FAIL, or a non-str ``updated_at`` returned None); new, it is skipped
  and the older formal FAIL is returned.
- C2: a formal claim whose version review_classify does not return (an unkinded
  int version 0 or below, ``review_kind`` formal with a version outside 1 to
  9999 or not an int): old, a candidate; new, skipped.
- C3: a stored word that is a str subclass equal to FAIL or FIX: old, the text;
  new, None.

A stored ruling claim at version 91 or above is recognised and is not a
change: as before (the old ``review_kind`` gave None there, while below 91 it
gave formal), it is skipped, so an older formal FAIL is still returned. The
reader asks review_classify.is_before_security_versions for that boundary.
Below 91 a stored ruling claim is a candidate, and its stored word is read as a
formal word, as before: a stored FAIL or FIX gives its text, RULING gives none.
An item that is not exactly a dict (a dict subclass, which review_classify
recognises) is skipped, as before.

_comment_result_text
- C5: a claim of unknown kind without a ``purpose`` key (a ``review_kind``
  other than formal or security, an unkinded version 91 or above, a missing,
  bool or non-int version, a str subclass kind): old, the held text; new, None.
- C6: a formal or security claim whose version review_classify does not
  return: old, the held text; new, None.
- C7: a held word that is a str subclass equal to FAIL or FIX: old, the text;
  new, None.

The fixtures are plain synthetic dicts: hex filler identifiers and review
words only, no credential-shaped string.
"""

import unittest

from llmtool import review_classify, review_result


TASK, RUN, HEAD, CONTRACT = 'a' * 32, 'b' * 32, 'c' * 40, 'd' * 64
EXECUTOR, PR = 'executor-d6', 42
T0, T1, T2 = '2026-12-01T00:00:00Z', '2026-12-02T00:00:00Z', '2026-12-03T00:00:00Z'
FORMAL_TEXT = ('Verdict: FAIL | Version: v1 | HEAD: ' + HEAD +
               '\nFinding: F1 [High] tools/a.py:3 the guard is missing')
OTHER_TEXT = ('Verdict: FAIL | Version: v2 | HEAD: ' + HEAD +
              '\nFinding: F1 [High] tools/b.py:9 another gap')
COMMENT_ID = 7

_DROP = object()


class _Word(str):
    pass


class _Claim(dict):
    pass


def _apply(item, changes):
    for key, value in changes.items():
        if value is _DROP:
            item.pop(key, None)
        else:
            item[key] = value
    return item


def _completed(*, version=1, updated_at=T1, verdict='FAIL', text=FORMAL_TEXT, **changes):
    claim = {'state': 'COMPLETED', 'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
             'version': version, 'updated_at': updated_at,
             'review_result': {'head': HEAD, 'task_id': TASK, 'verdict': verdict,
                               'review_text': text}}
    return _apply(claim, changes)


def _ruling(*, version=2, updated_at=T2, **changes):
    """A stored ruling claim (the shape review_classify recognises as ruling)."""
    claim = {'purpose': 'dispute_ruling', 'reviewer': 'claude-reviewer',
             'dispute': {'pr': PR, 'finding_id': 'F1', 'head_sha': HEAD, 'review_version': 1,
                         'dispute_text_sha256': 'e' * 64},
             'state': 'COMPLETED', 'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
             'version': version, 'updated_at': updated_at,
             'review_result': {'verdict': 'RULING', 'outcome': 'UPHELD', 'head': HEAD,
                               'task_id': TASK, 'review_text': OTHER_TEXT}}
    return _apply(claim, changes)


def _task(*claims, events=()):
    return {'task_id': TASK, 'run_id': RUN, 'task_binding': {'contract_digest': CONTRACT},
            'review_dispatch_claim': list(claims), 'completion_events': list(events)}


def _body(task, **kwargs):
    return review_result.diagnosis_review_body(task, HEAD, EXECUTOR, **kwargs)


# Unknown claims for diagnosis_review_body: (case, change id, changes). Each is
# built as a newer COMPLETED FAIL with OTHER_TEXT.
DIAGNOSIS_UNKNOWN = (
    ('review_kind other', None, {'review_kind': 'other'}),
    ('unkinded version 91', None, {'version': 91}),
    ('purpose other value', 'C1', {'purpose': 'other'}),
    ('broken ruling shape', 'C1', {'purpose': 'dispute_ruling'}),
    ('purpose with review_kind formal', 'C1', {'purpose': 'other', 'review_kind': 'formal'}),
    ('unkinded missing version', 'C1', {'version': _DROP}),
    ('unkinded bool version', 'C1', {'version': True}),
    ('unkinded str version', 'C1', {'version': '2'}),
    ('str subclass kind', 'C1', {'review_kind': _Word('formal')}),
    ('unkinded version 0', 'C2', {'version': 0}),
    ('unkinded version -1', 'C2', {'version': -1}),
    ('formal key, version 10000', 'C2', {'review_kind': 'formal', 'version': 10000}),
    ('formal key, str version', 'C2', {'review_kind': 'formal', 'version': '2'}),
    ('formal key, no version', 'C2', {'review_kind': 'formal', 'version': _DROP}),
)


class DiagnosisRecognisedTests(unittest.TestCase):
    """Recognised claims: the result is the one the reader gave before."""

    def test_formal_claims_return_their_fail_or_fix(self):
        for case, changes in (('unkinded version 1', {}),
                              ('formal key, version 1', {'review_kind': 'formal'}),
                              ('formal key, version 95',
                               {'review_kind': 'formal', 'version': 95})):
            for verdict, expected in (('FAIL', FORMAL_TEXT), ('FIX', FORMAL_TEXT),
                                      ('PASS', None), ('BLOCKED', None)):
                with self.subTest(case=case, verdict=verdict):
                    claim = _completed(verdict=verdict, **changes)
                    self.assertEqual(review_classify.classify_item_kind(claim), 'formal')
                    self.assertEqual(review_result.review_kind(claim), 'formal')
                    self.assertEqual(_body(_task(claim)), expected)

    def test_findings_follow_the_body(self):
        task = _task(_completed())
        self.assertEqual(review_result.diagnosis_findings(task, HEAD, EXECUTOR, pr=PR),
                         ('High tools/a.py:3 the guard is missing',))

    def test_version_argument_matches_the_classified_version(self):
        task = _task(_completed(version=3))
        self.assertEqual(_body(task, version=3), FORMAL_TEXT)
        self.assertIsNone(_body(task, version=1))

    def test_newest_formal_claim_is_read(self):
        older = _completed(version=1, updated_at=T1)
        newer = _completed(version=2, updated_at=T2, text=OTHER_TEXT)
        self.assertEqual(_body(_task(older, newer)), OTHER_TEXT)
        self.assertEqual(_body(_task(newer, older)), OTHER_TEXT)
        same_time = _completed(version=2, updated_at=T1, text=OTHER_TEXT)
        self.assertEqual(_body(_task(older, same_time)), OTHER_TEXT)
        self.assertEqual(_body(_task(older, newer), before=T1), FORMAL_TEXT)

    def test_security_claim_is_not_a_candidate(self):
        security = _completed(version=91, updated_at=T2, text=OTHER_TEXT,
                              review_kind='security')
        self.assertEqual(review_classify.classify_item_kind(security), 'security')
        self.assertIsNone(_body(_task(security)))
        self.assertEqual(_body(_task(_completed(), security)), FORMAL_TEXT)
        self.assertEqual(_body(_task(_completed(), dict(security, updated_at=None))),
                         FORMAL_TEXT)

    def test_newer_ruling_leaves_no_text_and_older_ruling_changes_nothing(self):
        newer = _ruling(version=2, updated_at=T2)
        self.assertEqual(review_classify.classify_item_kind(newer), 'ruling')
        # Below version 91 the old review_kind read a ruling as formal.
        self.assertEqual(review_result.review_kind(newer), 'formal')
        self.assertIsNone(_body(_task(_completed(), newer)))
        self.assertIsNone(_body(_task(newer)))
        older = _ruling(version=2, updated_at=T0)
        self.assertEqual(_body(_task(_completed(), older)), FORMAL_TEXT)
        # Below version 91 the old reader read a ruling's stored word as a
        # formal word, so a stored FAIL or FIX still gives the ruling's text.
        for word in ('FAIL', 'FIX'):
            with self.subTest(word=word):
                failing = _ruling(updated_at=T2)
                failing['review_result']['verdict'] = word
                self.assertEqual(_body(_task(_completed(), failing)), OTHER_TEXT)
                self.assertEqual(_body(_task(failing)), OTHER_TEXT)
        for word in ('PASS', 'BLOCKED', 'RULING'):
            with self.subTest(word=word):
                other = _ruling(updated_at=T2)
                other['review_result']['verdict'] = word
                self.assertIsNone(_body(_task(_completed(), other)))
        # From version 91 a ruling holding a FAIL word is still skipped.
        skipped = _ruling(version=91, updated_at=T2)
        skipped['review_result']['verdict'] = 'FAIL'
        self.assertEqual(_body(_task(_completed(), skipped)), FORMAL_TEXT)
        # A ruling with a non-str time stops the read, as a formal claim does.
        self.assertIsNone(_body(_task(_completed(), _ruling(updated_at=None))))

    def test_ruling_from_version_91_is_skipped_as_before(self):
        for version in (91, 92, 9999):
            with self.subTest(version=version):
                ruling = _ruling(version=version, updated_at=T2)
                self.assertEqual(review_classify.classify_item_kind(ruling), 'ruling')
                self.assertEqual(review_classify.classify_item_version(ruling), version)
                # The old review_kind gave None here, so the ruling was skipped
                # and the older formal FAIL was returned; it still is.
                self.assertIsNone(review_result.review_kind(ruling))
                self.assertEqual(_body(_task(_completed(), ruling)), FORMAL_TEXT)
                self.assertEqual(_body(_task(ruling, _completed())), FORMAL_TEXT)
                self.assertIsNone(_body(_task(ruling)))
                # Skipped before its time is read, as before.
                self.assertEqual(_body(_task(_completed(), dict(ruling, updated_at=None))),
                                 FORMAL_TEXT)
        # Version 90 is still a candidate, so a newer one leaves no text.
        ruling_90 = _ruling(version=90, updated_at=T2)
        self.assertEqual(review_result.review_kind(ruling_90), 'formal')
        self.assertIsNone(_body(_task(_completed(), ruling_90)))


class DiagnosisUnknownTests(unittest.TestCase):
    """Unknown claims are skipped by themselves (C1, C2, C3)."""

    def test_unknown_claim_alone_gives_no_text(self):
        for case, _change, changes in DIAGNOSIS_UNKNOWN:
            with self.subTest(case=case):
                claim = _completed(version=2, updated_at=T2, text=OTHER_TEXT)
                claim = _apply(claim, changes)
                self.assertEqual(review_classify.classify_item_version(claim),
                                 review_classify.UNKNOWN)
                self.assertIsNone(_body(_task(claim)))

    def test_unknown_claim_does_not_change_the_recognised_result(self):
        for case, _change, changes in DIAGNOSIS_UNKNOWN:
            for updated_at in (T2, None):
                with self.subTest(case=case, updated_at=updated_at):
                    unknown = _apply(_completed(version=2, updated_at=updated_at,
                                                text=OTHER_TEXT), changes)
                    for claims in ((_completed(), unknown), (unknown, _completed())):
                        self.assertEqual(_body(_task(*claims)), FORMAL_TEXT)

    def test_unknown_claim_does_not_hide_a_newer_ruling(self):
        for case, _change, changes in DIAGNOSIS_UNKNOWN:
            with self.subTest(case=case):
                unknown = _apply(_completed(version=2, updated_at=T2, text=OTHER_TEXT),
                                 changes)
                ruling = _ruling(version=2, updated_at=T2)
                self.assertIsNone(_body(_task(_completed(), ruling, unknown)))
                self.assertIsNone(_body(_task(unknown, _completed(), ruling)))

    def test_non_dict_items_are_skipped(self):
        for item in (None, 'claim', 3, ['claim']):
            with self.subTest(item=item):
                self.assertEqual(_body(_task(item, _completed())), FORMAL_TEXT)

    def test_dict_subclass_claims_are_skipped_as_before(self):
        # review_classify recognises a dict subclass, but the reader skipped
        # every item that is not exactly a dict, and still does.
        for case, claim in (
                ('formal', _completed(version=2, updated_at=T2, text=OTHER_TEXT)),
                ('formal FIX', _completed(version=2, updated_at=T2, text=OTHER_TEXT,
                                          verdict='FIX')),
                ('ruling', _ruling(version=2, updated_at=T2)),
                ('formal, non-str time', _completed(version=2, updated_at=None,
                                                    text=OTHER_TEXT))):
            with self.subTest(case=case):
                subclass = _Claim(claim)
                self.assertNotEqual(review_classify.classify_item_kind(subclass),
                                    review_classify.UNKNOWN)
                self.assertIsNone(_body(_task(subclass)))
                self.assertEqual(_body(_task(_completed(), subclass)), FORMAL_TEXT)
                self.assertEqual(_body(_task(subclass, _completed())), FORMAL_TEXT)
                # The same claim as an exact dict is still a candidate.
                if case in ('formal', 'formal FIX'):
                    self.assertEqual(_body(_task(_completed(), dict(claim))), OTHER_TEXT)

    def test_c3_str_subclass_word_gives_no_text(self):
        for word in ('FAIL', 'FIX'):
            with self.subTest(word=word):
                self.assertIsNone(_body(_task(_completed(verdict=_Word(word)))))
                self.assertEqual(_body(_task(_completed(verdict=word))), FORMAL_TEXT)

    def test_other_words_give_no_text(self):
        for word in ('fail', ' FAIL', 'RULING', 'REVIEW_FAIL', None, 1):
            with self.subTest(word=word):
                self.assertIsNone(_body(_task(_completed(verdict=word))))


def _held(version_for_id, *, verdict='FAIL', text=FORMAL_TEXT):
    """A held comment result and the REVIEWER event that records its text."""
    event_id = review_result.verdict_event_id(
        TASK, RUN, HEAD, version_for_id, 'REVIEW_FAIL', COMMENT_ID)
    held = {'task_id': TASK, 'run_id': RUN, 'contract_digest': CONTRACT, 'head': HEAD,
            'verdict': verdict, 'review_text': text, 'comment_id': COMMENT_ID,
            'event_id': event_id, 'recorded_at': T1}
    event = {'event_id': event_id, 'source': 'REVIEWER', 'source_sha': HEAD,
             'review_text_sha256': review_result.review_text_digest(text)}
    return held, event


def _dispatched(*, version=1, verdict='FAIL', **changes):
    """A DISPATCHED claim holding a bound text, and its task.

    The event ID hashes the claim's raw version, so the old reader would have
    returned the text for every shape that had no purpose key.
    """
    claim = {'state': 'DISPATCHED', 'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
             'updated_at': T1}
    # version goes through _apply too, so version=_DROP removes the key
    # instead of storing the sentinel.
    claim = _apply(claim, dict(changes, version=version))
    held, event = _held(claim.get('version'), verdict=verdict)
    claim['comment_result'] = held
    return claim, _task(claim, events=[event])


class CommentResultTextTests(unittest.TestCase):
    def test_recognised_formal_and_security_claims_hold_their_text(self):
        for case, changes in (('unkinded version 1', {}),
                              ('formal key', {'review_kind': 'formal'}),
                              ('security key, version 91',
                               {'review_kind': 'security', 'version': 91}),
                              ('security key, version 1', {'review_kind': 'security'})):
            for verdict in ('FAIL', 'FIX'):
                with self.subTest(case=case, verdict=verdict):
                    claim, task = _dispatched(verdict=verdict, **changes)
                    self.assertIn(review_classify.classify_item_kind(claim),
                                  ('formal', 'security'))
                    self.assertEqual(review_result._comment_result_text(task, claim),
                                     FORMAL_TEXT)

    def test_held_text_reaches_diagnosis(self):
        _claim, task = _dispatched()
        self.assertEqual(_body(task), FORMAL_TEXT)
        self.assertEqual(_body(task, before=T1), FORMAL_TEXT)
        self.assertIsNone(_body(task, before=T0))

    def test_ruling_claim_holds_no_text(self):
        claim = _ruling(state='DISPATCHED')
        held, event = _held(claim['version'])
        claim['comment_result'] = held
        self.assertEqual(review_classify.classify_item_kind(claim), 'ruling')
        self.assertIsNone(review_result._comment_result_text(_task(claim, events=[event]),
                                                             claim))

    def test_other_words_hold_no_text(self):
        for word in ('PASS', 'BLOCKED', 'fail', 'REVIEW_FAIL', None):
            with self.subTest(word=word):
                claim, task = _dispatched(verdict=word)
                self.assertIsNone(review_result._comment_result_text(task, claim))

    def test_c7_str_subclass_word_holds_no_text(self):
        claim, task = _dispatched(verdict=_Word('FAIL'))
        self.assertIsNone(review_result._comment_result_text(task, claim))

    def test_c5_c6_unknown_claims_hold_no_text(self):
        for case, changes in (
                ('C5 review_kind other', {'review_kind': 'other'}),
                ('C5 unkinded version 91', {'version': 91}),
                ('C5 missing version', {'version': _DROP}),
                ('C5 bool version', {'version': True}),
                ('C5 str version', {'version': '1'}),
                ('C5 str subclass kind', {'review_kind': _Word('formal')}),
                ('C6 unkinded version 0', {'version': 0}),
                ('C6 formal key, version 10000', {'review_kind': 'formal', 'version': 10000}),
                ('C6 security key, no version', {'review_kind': 'security', 'version': _DROP}),
                ('unknown purpose', {'purpose': 'other'})):
            with self.subTest(case=case):
                claim, task = _dispatched(**changes)
                self.assertEqual(review_classify.classify_item_version(claim),
                                 review_classify.UNKNOWN)
                self.assertIsNone(review_result._comment_result_text(task, claim))

    def test_unbound_text_still_holds_nothing(self):
        claim, task = _dispatched()
        self.assertIsNone(review_result._comment_result_text(
            dict(task, completion_events=[]), claim))
        self.assertIsNone(review_result._comment_result_text(
            task, dict(claim, state='COMPLETED')))
        self.assertIsNone(review_result._comment_result_text(
            dict(task, run_id='e' * 32), claim))


if __name__ == '__main__':
    unittest.main()
