"""#2680 P1-4: the diagnosis-review-body and comment-result-text readers classify
through review_classify.

``review_result.diagnosis_review_body`` and ``review_result._comment_result_text``
take every claim kind, version and verdict-word decision from
``llmtool.review_classify``. For a claim it recognises they behave as on main;
a claim it answers unknown for builds no result and is skipped by itself.

Each "main:" note names the result the reader on main gave for the same input,
read from the code on main (not observed in a run).

The fixtures are synthetic claim shapes. No string here is credential-shaped:
the IDs are readable labels and the hex values are repeated test patterns.
"""

from pathlib import Path
import types
import unittest

from llmtool import review_classify, review_result
from test_review_classify_guard_2680 import scan_source


TASK = 'task-2680'
RUN = 'run-2680'
CONTRACT = 'contract-2680'
EXECUTOR = 'developer-d6'
PR = 2680
HEAD = 'ab' * 20
DISPUTE_TEXT_HASH = '0123456789abcdef' * 4
OLD = '2026-12-01T00:00:00Z'
NEW = '2026-12-02T00:00:00Z'
TEXT = ('Verdict: FAIL | Version: v1 | HEAD: ' + HEAD +
        '\nFinding: F1 [High] a.py:2 guard missing')
NEWER_TEXT = ('Verdict: FAIL | Version: v2 | HEAD: ' + HEAD +
              '\nFinding: F1 [High] b.py:9 another gap')
RULING_TEXT = 'Ruling: UPHELD\nsynthetic arbiter text'

_DROP = object()


class _FormalStr(str):
    """A str subclass equal to a listed word."""


class _ClaimMapping(dict):
    """A recognised claim held in a mapping type that is not exactly a dict."""


def _apply(item, changes):
    for key, value in changes.items():
        if value is _DROP:
            item.pop(key, None)
        else:
            item[key] = value
    return item


def _formal(version=1, at=OLD, verdict='FAIL', text=TEXT, **changes):
    """A COMPLETED formal claim with its stored verdict."""
    claim = {'state': 'COMPLETED', 'executor_task': EXECUTOR, 'pr': PR,
             'head_sha': HEAD, 'version': version, 'updated_at': at,
             'review_result': {'head': HEAD, 'task_id': TASK, 'verdict': verdict,
                               'review_text': text}}
    return _apply(claim, changes)


def _ruling(version, at=NEW, verdict='RULING', text=RULING_TEXT, **changes):
    """A stored dispute ruling claim that review_classify recognises."""
    claim = _formal(version, at, verdict, text)
    claim.update(purpose='dispute_ruling', reviewer='claude-reviewer',
                 dispute={'pr': PR, 'finding_id': 'F1', 'head_sha': HEAD,
                          'review_version': 1,
                          'dispute_text_sha256': DISPUTE_TEXT_HASH})
    return _apply(claim, changes)


def _task(*claims):
    return {'task_id': TASK, 'run_id': RUN, 'task_binding': {'contract_digest': CONTRACT},
            'review_dispatch_claim': list(claims)}


def _body(task, **kwargs):
    return review_result.diagnosis_review_body(task, HEAD, EXECUTOR, **kwargs)


# Claims review_classify answers unknown for (kind or version) that
# review_result.review_kind on main reads as formal. (name, claim changes).
UNKNOWN_SHAPES = (
    ('version missing', {'version': _DROP}),
    ('version is a bool', {'version': True}),
    ('version is a str', {'version': '1'}),
    ('review_kind is a str subclass', {'review_kind': _FormalStr('formal')}),
    ('purpose with another value', {'purpose': 'future_purpose'}),
    ('formal key, version 0', {'review_kind': 'formal', 'version': 0}),
    ('formal key, version 10000', {'review_kind': 'formal', 'version': 10000}),
)


def _unknown_formal(changes, **kwargs):
    # The shape changes are applied last, so a 'version' change (including
    # its removal) reaches the claim instead of the version parameter.
    return _apply(_formal(**kwargs), dict(changes))


class _RecognisedMixin:
    def assert_recognised(self, claim, kind):
        self.assertEqual(review_classify.classify_item_kind(claim), kind)
        self.assertNotEqual(review_classify.classify_item_version(claim),
                            review_classify.UNKNOWN)

    def assert_unknown(self, claim):
        self.assertEqual(review_classify.classify_item_version(claim),
                         review_classify.UNKNOWN)


class DiagnosisRecognisedUnchangedTests(_RecognisedMixin, unittest.TestCase):
    """Recognised claims: the same result as the reader on main."""

    def test_formal_fail_and_fix_are_returned_and_other_words_are_not(self):
        for claim_changes in ({}, {'review_kind': 'formal'},
                              {'review_kind': 'formal', 'version': 95}):
            for verdict, want in (('FAIL', TEXT), ('FIX', TEXT), ('PASS', None),
                                  ('BLOCKED', None), ('RULING', None)):
                with self.subTest(claim=claim_changes, verdict=verdict):
                    claim = _formal(verdict=verdict, **claim_changes)
                    self.assert_recognised(claim, 'formal')
                    self.assertEqual(_body(_task(claim)), want)

    def test_findings_follow_the_body(self):
        task = _task(_formal())
        self.assertEqual(review_result.diagnosis_findings(task, HEAD, EXECUTOR, pr=PR),
                         ('High a.py:2 guard missing',))

    def test_security_claim_is_skipped(self):
        security = _formal(version=91, at=NEW, text=NEWER_TEXT, review_kind='security')
        self.assert_recognised(security, 'security')
        self.assertIsNone(_body(_task(security)))
        self.assertEqual(_body(_task(_formal(), security)), TEXT)

    def test_earlier_formal_fail_then_newer_ruling_claim_of_any_version(self):
        # main: review_kind reads a ruling below version 91 as formal, so it is
        # the latest claim and its word is no FAIL; from 91 it is skipped.
        for version, want in ((2, None), (90, None), (91, TEXT), (95, TEXT),
                              (9999, TEXT)):
            for state_changes in ({}, {'state': 'CLAIMED', 'review_result': _DROP},
                                  {'verdict': 'BLOCKED', 'text': ''}):
                with self.subTest(version=version, state=state_changes):
                    changes = dict(state_changes)
                    kwargs = {key: changes.pop(key) for key in ('verdict', 'text')
                              if key in changes}
                    ruling = _ruling(version, **kwargs, **changes)
                    self.assert_recognised(ruling, 'ruling')
                    self.assertEqual(_body(_task(_formal(), ruling)), want)
        # The version filter still selects the formal claim on main and here.
        self.assertEqual(_body(_task(_formal(), _ruling(2)), version=1), TEXT)
        # A ruling read as the latest claim never holds a comment text.
        held = _ruling(2, state='DISPATCHED', review_result=_DROP,
                       comment_result={'verdict': 'FAIL'})
        self.assert_recognised(held, 'ruling')
        self.assertIsNone(_body(_task(_formal(), held)))

    def test_recognised_ruling_whose_stored_word_is_a_fail_or_fix(self):
        # main: a ruling below version 91 is formal there and its stored FAIL or
        # FIX word is read like a formal one.
        for verdict in ('FAIL', 'FIX'):
            with self.subTest(verdict=verdict):
                low = _ruling(2, verdict=verdict, text=NEWER_TEXT)
                self.assert_recognised(low, 'ruling')
                self.assertEqual(_body(_task(low)), NEWER_TEXT)
                self.assertEqual(_body(_task(_formal(), low)), NEWER_TEXT)
                high = _ruling(95, verdict=verdict, text=NEWER_TEXT)
                self.assert_recognised(high, 'ruling')
                self.assertIsNone(_body(_task(high)))
                self.assertEqual(_body(_task(_formal(), high)), TEXT)

    def test_recognised_claim_in_a_mapping_type_main_skips(self):
        newer = _ClaimMapping(_formal(version=2, at=NEW, text=NEWER_TEXT))
        self.assert_recognised(newer, 'formal')
        self.assertIsNone(_body(_task(newer)))
        self.assertEqual(_body(_task(_formal(), newer)), TEXT)
        # A bad timestamp on such a claim does not stop the reader either.
        self.assertEqual(_body(_task(_formal(), _ClaimMapping(
            _formal(version=2, updated_at=None)))), TEXT)

    def test_a_recognised_candidate_without_a_timestamp_still_returns_none(self):
        self.assertIsNone(_body(_task(_formal(), _formal(version=2, updated_at=None))))

    def test_latest_by_time_then_version(self):
        task = _task(_formal(), _formal(version=2, verdict='FIX', text=NEWER_TEXT))
        self.assertEqual(_body(task), NEWER_TEXT)
        self.assertEqual(_body(task, version=1), TEXT)
        self.assertEqual(_body(_task(_formal(at=NEW), _formal(version=2, text=NEWER_TEXT))),
                         TEXT)
        self.assertIsNone(_body(_task(_formal(at=NEW)), before=OLD))

    def test_stored_result_held_in_a_dict_subclass_is_read(self):
        claim = _formal()
        claim['review_result'] = _ClaimMapping(claim['review_result'])
        self.assertEqual(_body(_task(claim)), TEXT)


class DiagnosisUnknownClaimTests(_RecognisedMixin, unittest.TestCase):
    """Claims review_classify answers unknown for: visible changes from main."""

    def test_an_unknown_claim_alone_builds_no_result(self):
        # main: review_kind read each as formal and returned its text.
        for name, changes in UNKNOWN_SHAPES:
            with self.subTest(name=name):
                claim = _unknown_formal(changes)
                self.assert_unknown(claim)
                self.assertIsNone(_body(_task(claim)))

    def test_an_unknown_newer_claim_is_skipped_by_itself(self):
        # main: the newer unknown claim was the latest claim and its text was
        # returned (or None for a non-FAIL word); here the recognised FAIL is.
        for name, changes in UNKNOWN_SHAPES:
            for verdict in ('FAIL', 'PASS'):
                with self.subTest(name=name, verdict=verdict):
                    newer = _unknown_formal(changes, at=NEW, verdict=verdict,
                                            text=NEWER_TEXT)
                    self.assertEqual(_body(_task(_formal(), newer)), TEXT)

    def test_an_unknown_claim_without_a_timestamp_does_not_stop_the_reader(self):
        # main: returned None for the whole Task.
        for name, changes in UNKNOWN_SHAPES:
            with self.subTest(name=name):
                broken = _unknown_formal(changes, updated_at=None)
                self.assertEqual(_body(_task(_formal(), broken)), TEXT)

    def test_an_unknown_ruling_shape_is_skipped(self):
        # main: read as formal below version 91 (no review_kind key) or by its key.
        for changes in ({'review_kind': 'formal'}, {'reviewer': 'other-reviewer'},
                        {'dispute': {}}):
            with self.subTest(changes=changes):
                ruling = _ruling(2, verdict='FAIL', text=NEWER_TEXT, **changes)
                self.assertEqual(review_classify.classify_item_kind(ruling),
                                 review_classify.UNKNOWN)
                self.assertEqual(_body(_task(_formal(), ruling)), TEXT)
                self.assertIsNone(_body(_task(ruling)))

    def test_a_stored_word_or_result_review_classify_answers_unknown_for(self):
        # main: a str subclass equal to FAIL and a non-dict mapping returned the
        # text; a list raised AttributeError. Here each builds no result.
        cases = (
            ('word str subclass', lambda result: dict(result, verdict=_FormalStr('FAIL'))),
            ('non-dict mapping', types.MappingProxyType),
            ('list', lambda result: ['FAIL']),
        )
        for name, change in cases:
            with self.subTest(name=name):
                claim = _formal()
                claim['review_result'] = change(claim['review_result'])
                self.assertIsNone(_body(_task(claim)))


def _held(version=1, verdict='FAIL', text=TEXT, comment_id=5):
    """A comment_result whose event ID hashes ``version`` as main would."""
    event_id = review_result.verdict_event_id(TASK, RUN, HEAD, version, 'REVIEW_FAIL',
                                              comment_id)
    return {'task_id': TASK, 'run_id': RUN, 'contract_digest': CONTRACT, 'head': HEAD,
            'verdict': verdict, 'review_text': text, 'comment_id': comment_id,
            'event_id': event_id, 'recorded_at': OLD}


def _dispatched(version=1, held=None, **changes):
    claim = {'state': 'DISPATCHED', 'executor_task': EXECUTOR, 'pr': PR,
             'head_sha': HEAD, 'version': version, 'updated_at': OLD,
             'comment_result': _held(version) if held is None else held}
    return _apply(claim, changes)


def _comment_task(*claims):
    task = _task(*claims)
    task['completion_events'] = [
        {'event_id': claim['comment_result']['event_id'], 'source': 'REVIEWER',
         'source_sha': HEAD,
         'review_text_sha256': review_result.review_text_digest(
             claim['comment_result']['review_text'])}
        for claim in claims if type(claim.get('comment_result')) is dict]
    return task


def _text(claim):
    return review_result._comment_result_text(_comment_task(claim), claim)


class CommentResultRecognisedUnchangedTests(_RecognisedMixin, unittest.TestCase):
    def test_formal_fail_and_fix_are_returned(self):
        for changes in ({}, {'review_kind': 'formal'}):
            for verdict in ('FAIL', 'FIX'):
                with self.subTest(changes=changes, verdict=verdict):
                    claim = _dispatched(held=_held(verdict=verdict), **changes)
                    self.assert_recognised(claim, 'formal')
                    self.assertEqual(_text(claim), TEXT)

    def test_other_held_words_are_not_returned(self):
        for verdict in ('PASS', 'BLOCKED', 'RULING', 'fail'):
            with self.subTest(verdict=verdict):
                self.assertIsNone(_text(_dispatched(held=_held(verdict=verdict))))

    def test_security_claim_reads_as_on_main(self):
        # main: no purpose key, so the held text was checked and returned.
        claim = _dispatched(91, review_kind='security')
        self.assert_recognised(claim, 'security')
        self.assertEqual(_text(claim), TEXT)

    def test_ruling_claim_holds_no_text(self):
        claim = _ruling(2, state='DISPATCHED', review_result=_DROP, comment_result=_held(2))
        self.assert_recognised(claim, 'ruling')
        self.assertIsNone(_text(claim))

    def test_state_binding_and_event_checks_are_unchanged(self):
        claim = _dispatched()
        task = _comment_task(claim)
        self.assertIsNone(review_result._comment_result_text(
            task, dict(claim, state='COMPLETED')))
        self.assertIsNone(review_result._comment_result_text(
            dict(task, completion_events=[]), claim))
        self.assertIsNone(review_result._comment_result_text(
            dict(task, run_id='run-other'), claim))
        self.assertIsNone(_text(_dispatched(held=dict(_held(), head='cd' * 20))))

    def test_through_the_diagnosis_reader(self):
        claim = _dispatched()
        self.assertEqual(_body(_comment_task(claim), pr=PR, version=1), TEXT)


class CommentResultUnknownClaimTests(_RecognisedMixin, unittest.TestCase):
    def test_an_unknown_claim_holds_no_text(self):
        # main: the held text was returned; its event ID hashed the raw version.
        for name, changes in UNKNOWN_SHAPES:
            with self.subTest(name=name):
                raw = changes.get('version', 1)
                held = _held(None if raw is _DROP else raw)
                claim = _apply(_dispatched(held=held), dict(changes))
                self.assert_unknown(claim)
                self.assertIsNone(_text(claim))

    def test_a_held_word_review_classify_answers_unknown_for(self):
        # main: a str subclass equal to FAIL was accepted.
        self.assertIsNone(_text(_dispatched(held=_held(verdict=_FormalStr('FAIL')))))

    def test_an_unknown_dispatched_claim_is_skipped_by_the_diagnosis_reader(self):
        # main: the newer unknown claim was the latest and its text returned.
        for name, changes in UNKNOWN_SHAPES:
            with self.subTest(name=name):
                raw = changes.get('version', 1)
                held = _held(None if raw is _DROP else raw, text=NEWER_TEXT)
                newer = _apply(_dispatched(held=held, updated_at=NEW), dict(changes))
                self.assertEqual(_body(_comment_task(_formal(), newer)), TEXT)


class GuardTests(unittest.TestCase):
    def test_the_two_readers_read_no_kind_version_or_word_directly(self):
        source = Path(review_result.__file__).read_text(encoding='utf-8')
        found = scan_source(source)
        self.assertNotIn('diagnosis_review_body', found)
        self.assertNotIn('_comment_result_text', found)


if __name__ == '__main__':
    unittest.main()
