"""#2680 P1-4: the review_result readers classify through review_classify.

``review_result.diagnosis_review_body``, ``_comment_result_text``,
``_claim_for``, ``_completed_claim_result`` and the two settle readers take
every claim kind, version and verdict-word decision from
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
from llmtool.errors import LLMToolError
from test_review_classify_guard_2680 import scan_source


TASK = 'task-2680'
RUN = 'run-2680'
CONTRACT = 'contract-2680'
EXECUTOR = 'developer-d6'
PR = 2680
HEAD = 'ab' * 20
SETTLE_TASK = 'a' * 32
SETTLE_RUN = 'b' * 32
SETTLE_CONTRACT = 'c' * 64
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

    def test_security_claim_is_used_only_without_a_formal_candidate(self):
        # #3783: a formal candidate always wins; a security claim alone at the
        # head is the FAIL a Debug or an RCA explains.
        security = _formal(version=91, at=NEW, text=NEWER_TEXT, review_kind='security')
        self.assert_recognised(security, 'security')
        self.assertEqual(_body(_task(security)), NEWER_TEXT)
        self.assertEqual(_body(_task(_formal(), security)), TEXT)

    def test_earlier_formal_fail_then_newer_ruling_claim_of_any_version(self):
        # #3812 changes the earlier main parity on purpose. main: review_kind
        # read a ruling below version 91 as formal, so it was the latest claim
        # and its word was no FAIL (None), which hid the FAIL it ruled on and
        # refused AI Debug (Task 71488b36, PR 3722). Now a ruling claim of any
        # version is never a candidate, so the formal FAIL text is returned.
        for version, want in ((2, TEXT), (90, TEXT), (91, TEXT), (95, TEXT),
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
        # A ruling claim holding a comment text is skipped too (#3812).
        held = _ruling(2, state='DISPATCHED', review_result=_DROP,
                       comment_result={'verdict': 'FAIL'})
        self.assert_recognised(held, 'ruling')
        self.assertEqual(_body(_task(_formal(), held)), TEXT)
        self.assertIsNone(_body(_task(held)))

    def test_recognised_ruling_whose_stored_word_is_a_fail_or_fix(self):
        # #3812 changes the earlier main parity on purpose. main: a ruling
        # below version 91 was formal there and its stored FAIL or FIX word was
        # read like a formal one. Now a ruling claim of any version is never a
        # candidate, whatever word it stores.
        for verdict in ('FAIL', 'FIX'):
            with self.subTest(verdict=verdict):
                low = _ruling(2, verdict=verdict, text=NEWER_TEXT)
                self.assert_recognised(low, 'ruling')
                self.assertIsNone(_body(_task(low)))
                self.assertEqual(_body(_task(_formal(), low)), TEXT)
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


def _verdict_body(version=1, verdict='FAIL', actor='Claude',
                  task_id=TASK, run_id=RUN, contract=CONTRACT):
    """A bound verdict comment body with the marker, status and binding lines."""
    marker = 'PASS' if verdict == 'PASS' else 'FIX' if verdict == 'FIX' else 'FAIL'
    lines = [
        f'<!-- activity: type=review_verdict actor={actor} target=PM status={marker} -->',
        f'Verdict: {verdict} | Version: v{version} | HEAD: {HEAD}',
        f'LLMTOOL-REVIEW-BINDING v1 task={task_id} run={run_id} contract={contract} head={HEAD}',
    ]
    if verdict == 'PASS':
        lines.append('FORMAL SECURITY/FUNCTIONAL/QA ACCEPT')
    else:
        lines.append('Finding: F1 [High] a.py:2 guard missing')
    return '\n'.join(lines)


def _pass_comment(version=1, comment_id=5, stamp=NEW):
    return {'id': comment_id,
            'body': _verdict_body(version, 'PASS', task_id=SETTLE_TASK,
                                  run_id=SETTLE_RUN, contract=SETTLE_CONTRACT),
            'created_at': stamp, 'updated_at': stamp}


def _completed(version=1, verdict='FAIL', text=None, **changes):
    """A COMPLETED claim whose stored result binds this Task, run and contract."""
    claim = _formal(version=version, verdict=verdict,
                    text=_verdict_body(version, 'FAIL' if verdict == 'PASS' else verdict)
                    if text is None else text, **changes)
    claim['review_result'] = dict(claim['review_result'], run_id=RUN,
                                  contract_digest=CONTRACT)
    return claim


def _security_verdict_body(version=91, verdict='FAIL',
                           task_id=SETTLE_TASK, run_id=SETTLE_RUN,
                           contract=SETTLE_CONTRACT, head=HEAD):
    """A bound Codex security verdict body with the security marker and binding."""
    marker = 'PASS' if verdict == 'PASS' else 'FIX' if verdict == 'FIX' else 'FAIL'
    lines = [
        f'<!-- activity: type=security_review_verdict actor=Codex target=PM status={marker} -->',
        f'Verdict: {verdict} | Version: v{version} | HEAD: {head}',
        f'LLMTOOL-SECURITY-REVIEW-BINDING v1 task={task_id} run={run_id} contract={contract} head={head}',
    ]
    if verdict == 'PASS':
        lines.append('SECURITY ACCEPT')
    else:
        lines.append('Finding: F1 [High] a.py:2 guard missing')
    return '\n'.join(lines)


def _security_completed(version=91, verdict='FAIL', text=None, **changes):
    """A COMPLETED security claim whose stored result binds SETTLE_TASK/RUN/CONTRACT."""
    body = (_security_verdict_body(version=version, verdict=verdict)
            if text is None else text)
    claim = {'state': 'COMPLETED', 'executor_task': EXECUTOR, 'pr': PR,
             'head_sha': HEAD, 'version': version, 'updated_at': OLD,
             'review_kind': 'security',
             'review_result': {
                 'head': HEAD, 'task_id': SETTLE_TASK, 'run_id': SETTLE_RUN,
                 'contract_digest': SETTLE_CONTRACT,
                 'verdict': verdict, 'review_text': body}}
    return _apply(claim, changes)


def _security_completed_result(claim):
    task = {
        'task_id': SETTLE_TASK, 'run_id': SETTLE_RUN,
        'task_binding': {'contract_digest': SETTLE_CONTRACT},
        'review_dispatch_claim': [claim],
        'developer': {'provider_profile': 'agy',
                      'model': 'gemini-3.8-flash-medium'},
    }
    return review_result._completed_claim_result(
        task, claim, version=claim.get('version'))


def _completed_result(claim):
    task = dict(_task(claim), developer={'provider_profile': 'agy',
                                        'model': 'gemini-3.8-flash-medium'})
    return review_result._completed_claim_result(
        task, claim, version=claim.get('version'))


def _unknown_claim(version=1, **changes):
    """An UNKNOWN formal claim with a started Reviewer session, ready to settle."""
    claim = {'state': 'UNKNOWN', 'executor_task': EXECUTOR, 'pr': PR,
             'head_sha': HEAD, 'version': version, 'updated_at': NEW,
             'claimed_at': OLD, 'reviewer_task': 'reviewer-d6',
             'native_session_id': 'review-session'}
    return _apply(claim, changes)


def _unknown_ruling(version=2):
    return _apply(_ruling(version, at=NEW),
                  {'state': 'UNKNOWN', 'claimed_at': OLD,
                   'reviewer_task': 'reviewer-d6',
                   'native_session_id': 'review-session'})


def _settle_task(*claims):
    return {'task_id': SETTLE_TASK, 'run_id': SETTLE_RUN,
            'task_binding': {'contract_digest': SETTLE_CONTRACT},
            'review_dispatch_claim': list(claims),
            'developer': {'provider_profile': 'agy',
                          'model': 'gemini-3.8-flash-medium'}}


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


class ClaimForRecognisedTests(_RecognisedMixin, unittest.TestCase):
    """_claim_for: recognised claims keep the lookup they had on main."""

    def test_formal_security_and_ruling_lookups_are_unchanged(self):
        formal = _formal(version=1)
        security = _formal(version=91, review_kind='security')
        ruling = _ruling(2)
        task = _task(formal, security, ruling)

        claim, head = review_result._claim_for(
            task, executor_task=EXECUTOR, pr_number=PR, version=1, kind='formal')
        self.assertIs(claim, formal)
        self.assertEqual(head, HEAD)
        claim, _ = review_result._claim_for(
            task, executor_task=EXECUTOR, pr_number=PR, version=91, kind='security')
        self.assertIs(claim, security)
        # main: a recognised ruling below version 91 is looked up as formal, so
        # the caller's purpose refusal is reached.
        claim, _ = review_result._claim_for(
            task, executor_task=EXECUTOR, pr_number=PR, version=2, kind='formal')
        self.assertIs(claim, ruling)
        for version, kind in ((91, 'formal'), (2, 'security')):
            with self.subTest(version=version, kind=kind):
                with self.assertRaises(LLMToolError) as caught:
                    review_result._claim_for(
                        task, executor_task=EXECUTOR, pr_number=PR,
                        version=version, kind=kind)
                self.assertEqual(caught.exception.review_dispatch_code,
                                 'REVIEW_RESULT_CLAIM_MISSING')

    def test_a_ruling_in_the_security_space_is_not_a_formal_lookup(self):
        high = _ruling(95)
        self.assert_recognised(high, 'ruling')
        with self.assertRaises(LLMToolError) as caught:
            review_result._claim_for(
                _task(high), executor_task=EXECUTOR, pr_number=PR,
                version=95, kind='formal')
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_RESULT_CLAIM_MISSING')

    def test_a_dict_subclass_claim_is_found_like_a_plain_dictionary(self):
        plain = _formal()
        wrapped = _ClaimMapping(_formal())
        self.assertIs(review_result._claim_for(
            _task(plain), executor_task=EXECUTOR, pr_number=PR,
            version=1, kind='formal')[0], plain)
        # main: the old type(claim) is dict shape check returned MISSING here.
        self.assertIs(review_result._claim_for(
            _task(wrapped), executor_task=EXECUTOR, pr_number=PR,
            version=1, kind='formal')[0], wrapped)


class ClaimForUnknownTests(_RecognisedMixin, unittest.TestCase):
    """_claim_for: a claim review_classify answers unknown for is skipped."""

    def test_an_unknown_claim_alone_is_not_returned(self):
        for name, changes in UNKNOWN_SHAPES:
            with self.subTest(name=name):
                claim = _unknown_formal(changes)
                self.assert_unknown(claim)
                with self.assertRaises(LLMToolError) as caught:
                    review_result._claim_for(
                        _task(claim), executor_task=EXECUTOR, pr_number=PR,
                        version=claim.get('version'), kind='formal')
                self.assertEqual(caught.exception.review_dispatch_code,
                                 'REVIEW_RESULT_CLAIM_MISSING')

    def test_an_unknown_claim_does_not_stop_a_recognised_claim(self):
        # main: an unknown newer claim could be returned as the formal claim.
        for name, changes in UNKNOWN_SHAPES:
            with self.subTest(name=name):
                recognised = _formal()
                newer = _unknown_formal(changes, at=NEW)
                claim, head = review_result._claim_for(
                    _task(recognised, newer), executor_task=EXECUTOR,
                    pr_number=PR, version=1, kind='formal')
                self.assertIs(claim, recognised)
                self.assertEqual(head, HEAD)


class CompletedClaimResultRecognisedTests(_RecognisedMixin, unittest.TestCase):
    """_completed_claim_result: recognised stored words behave as on main."""

    def test_fail_fix_and_blocked_are_read(self):
        for verdict in ('FAIL', 'FIX', 'BLOCKED'):
            with self.subTest(verdict=verdict):
                claim = _completed(verdict=verdict)
                self.assert_recognised(claim, 'formal')
                latest, event_id = _completed_result(claim)
                self.assertEqual(latest[2], 'REVIEW_FAIL')
                self.assertEqual(
                    event_id,
                    review_result.verdict_event_id(
                        TASK, RUN, HEAD, 1, 'REVIEW_FAIL', latest[1]))

    def test_a_stored_pass_must_match_a_pass_comment(self):
        with self.assertRaises(LLMToolError) as caught:
            _completed_result(_completed(verdict='PASS'))
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_RESULT_INVALID')

    def test_security_claim_is_read_as_on_main(self):
        for verdict, expected_outcome in (('FAIL', 'REVIEW_FAIL'), ('PASS', 'REVIEW_PASS')):
            with self.subTest(verdict=verdict):
                claim = _security_completed(version=91, verdict=verdict)
                self.assert_recognised(claim, 'security')
                latest, event_id = _security_completed_result(claim)
                self.assertEqual(latest[2], expected_outcome)
                self.assertEqual(
                    event_id,
                    review_result.verdict_event_id(
                        SETTLE_TASK, SETTLE_RUN, HEAD, 91, expected_outcome,
                        latest[1], kind='security'))

    def test_security_claim_refuses_formal_verdict_body(self):
        formal_body = _verdict_body(
            91, 'FAIL', actor='Codex', task_id=SETTLE_TASK,
            run_id=SETTLE_RUN, contract=SETTLE_CONTRACT)
        claim = _security_completed(version=91, verdict='FAIL', text=formal_body)
        self.assert_recognised(claim, 'security')
        with self.assertRaises(LLMToolError) as caught:
            _security_completed_result(claim)
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_RESULT_INVALID')

    def test_security_claim_refuses_mismatched_security_binding(self):
        for field, bad_kwargs in (
                ('task_id', {'task_id': 'd' * 32}),
                ('run_id', {'run_id': 'e' * 32}),
                ('contract', {'contract': 'f' * 64}),
                ('head', {'head': 'cd' * 20})):
            with self.subTest(field=field):
                bad_body = _security_verdict_body(version=91, verdict='FAIL', **bad_kwargs)
                claim = _security_completed(version=91, verdict='FAIL', text=bad_body)
                self.assert_recognised(claim, 'security')
                with self.assertRaises(LLMToolError) as caught:
                    _security_completed_result(claim)
                self.assertEqual(caught.exception.review_dispatch_code,
                                 'REVIEW_RESULT_INVALID')

    def test_a_ruling_stored_ruling_word_refuses_as_on_main(self):
        claim = _ruling(2, verdict='RULING')
        self.assert_recognised(claim, 'ruling')
        with self.assertRaises(LLMToolError) as caught:
            _completed_result(claim)
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_RESULT_INVALID')

    def test_a_dict_subclass_claim_and_result_match_a_plain_dictionary(self):
        plain = _completed()
        wrapped = _ClaimMapping(_completed())
        wrapped['review_result'] = _ClaimMapping(wrapped['review_result'])
        plain_latest, plain_event = _completed_result(plain)
        wrapped_latest, wrapped_event = _completed_result(wrapped)
        self.assertEqual(wrapped_latest, plain_latest)
        self.assertEqual(wrapped_event, plain_event)
        # main: the old type(result) is dict shape check refused the wrapped result.
        self.assertIsInstance(wrapped['review_result'], _ClaimMapping)


class CompletedClaimResultUnknownTests(_RecognisedMixin, unittest.TestCase):
    """_completed_claim_result: unknown claims build no result."""

    def test_an_unknown_claim_refuses(self):
        # main: the stored four-word verdict was read whatever the claim kind or
        # version, so these built a result.
        for name, changes in UNKNOWN_SHAPES:
            with self.subTest(name=name):
                claim = _apply(_completed(), dict(changes))
                self.assert_unknown(claim)
                with self.assertRaises(LLMToolError) as caught:
                    _completed_result(claim)
                self.assertEqual(caught.exception.review_dispatch_code,
                                 'REVIEW_RESULT_INVALID')

    def test_a_stored_word_review_classify_answers_unknown_for_refuses(self):
        for verdict in ('RULING', 'MAYBE', _FormalStr('FAIL')):
            with self.subTest(verdict=verdict):
                claim = _completed()
                claim['review_result'] = dict(claim['review_result'], verdict=verdict)
                with self.assertRaises(LLMToolError) as caught:
                    _completed_result(claim)
                self.assertEqual(caught.exception.review_dispatch_code,
                                 'REVIEW_RESULT_INVALID')


class SettleCandidateTests(_RecognisedMixin, unittest.TestCase):
    """_settle_candidate and _settle_unknown_claim classify through review_classify."""

    def test_a_recognised_formal_or_security_claim_still_settles(self):
        for version, kind_changes in ((1, {}), (91, {'review_kind': 'security'})):
            with self.subTest(version=version):
                claim = _apply(_unknown_claim(version), kind_changes)
                self.assertNotEqual(review_classify.classify_item_version(claim),
                                    review_classify.UNKNOWN)
                self.assertTrue(review_result._settle_candidate(
                    _settle_task(claim), claim,
                    [_pass_comment(version)], head=HEAD, version=version))

    def test_a_ruling_claim_never_settles(self):
        for version in (2, 95):
            with self.subTest(version=version):
                claim = _unknown_ruling(version)
                self.assert_recognised(claim, 'ruling')
                self.assertFalse(review_result._settle_candidate(
                    _settle_task(claim), claim,
                    [_pass_comment(version)], head=HEAD, version=version))

    def test_an_unknown_claim_is_skipped_by_itself(self):
        # main: a claim with no purpose key settled whatever its kind or version.
        for name, changes in UNKNOWN_SHAPES:
            with self.subTest(name=name):
                claim = _unknown_claim()
                claim = _apply(claim, dict(changes))
                self.assert_unknown(claim)
                self.assertFalse(review_result._settle_candidate(
                    _settle_task(claim), claim,
                    [_pass_comment(claim.get('version') or 1)],
                    head=HEAD, version=claim.get('version') or 1))

    def test_a_dict_subclass_claim_gives_the_plain_dictionary_result(self):
        plain = _unknown_claim()
        wrapped = _ClaimMapping(_unknown_claim())
        for claim in (plain, wrapped):
            with self.subTest(claim=type(claim).__name__):
                self.assertTrue(review_result._settle_candidate(
                    _settle_task(claim), claim,
                    [_pass_comment()], head=HEAD, version=1))

    def test_settle_unknown_claim_delegates_the_same_result(self):
        class _RecordingStore:
            def __init__(self):
                self.calls = []

            def compare_and_update(self, *args, **kwargs):
                self.calls.append((args, kwargs))
                return {'record_sha256': 'synthetic'}

        plain = _unknown_claim()
        wrapped = _ClaimMapping(_unknown_claim())
        for claim in (plain, wrapped):
            with self.subTest(claim=type(claim).__name__):
                store = _RecordingStore()
                self.assertTrue(review_result._settle_unknown_claim(
                    store, _settle_task(claim), claim,
                    [_pass_comment()], head=HEAD, version=1))
                self.assertEqual(len(store.calls), 1)
        unknown = _apply(_unknown_claim(), {'purpose': 'future_purpose'})
        for claim in (unknown, _ClaimMapping(dict(unknown))):
            with self.subTest(claim=type(claim).__name__):
                store = _RecordingStore()
                self.assertFalse(review_result._settle_unknown_claim(
                    store, _settle_task(claim), claim,
                    [_pass_comment()], head=HEAD, version=1))
                self.assertEqual(store.calls, [])


def _claude_fail_comment(version=1, comment_id=5, stamp=NEW):
    body = _verdict_body(
        version, 'FAIL', actor='Claude', task_id=SETTLE_TASK,
        run_id=SETTLE_RUN, contract=SETTLE_CONTRACT).replace(
            'status=FAIL -->', 'status=FIX -->', 1)
    return {'id': comment_id, 'body': body,
            'created_at': stamp, 'updated_at': stamp}


class CommentVerdictTests(unittest.TestCase):
    """_comment_verdict classifies marker and status-line words via review_classify."""

    def test_recognised_claude_and_codex_words_behave_as_on_main(self):
        task = _settle_task()
        passed = _pass_comment()
        self.assertEqual(
            review_result._comment_verdict(passed, head=HEAD, version=1, task=task),
            (NEW, 5, 'REVIEW_PASS', 0))

        failed = _claude_fail_comment()
        self.assertEqual(
            review_result._comment_verdict(failed, head=HEAD, version=1, task=task),
            (NEW, 5, 'REVIEW_FAIL', 1))

        for verdict in ('FIX', 'BLOCKED'):
            with self.subTest(verdict=verdict):
                comment = {
                    'id': 6,
                    'body': _verdict_body(
                        1, verdict, actor='Claude', task_id=SETTLE_TASK,
                        run_id=SETTLE_RUN, contract=SETTLE_CONTRACT),
                    'created_at': NEW, 'updated_at': NEW,
                }
                self.assertEqual(
                    review_result._comment_verdict(
                        comment, head=HEAD, version=1, task=task),
                    (NEW, 6, 'REVIEW_FAIL', 1))

        codex_pass = {
            'id': 7,
            'body': _verdict_body(
                1, 'PASS', actor='Codex', task_id=SETTLE_TASK,
                run_id=SETTLE_RUN, contract=SETTLE_CONTRACT),
            'created_at': NEW, 'updated_at': NEW,
        }
        self.assertEqual(
            review_result._comment_verdict(
                codex_pass, head=HEAD, version=1, task=task),
            (NEW, 7, 'REVIEW_PASS', 0))

    def test_mismatched_marker_on_pass_is_fail(self):
        task = _settle_task()
        comment = _pass_comment()
        comment['body'] = comment['body'].replace('status=PASS -->', 'status=FIX -->', 1)
        self.assertEqual(
            review_result._comment_verdict(comment, head=HEAD, version=1, task=task),
            (NEW, 5, 'REVIEW_FAIL', 0))


class ClaudeFailResultTests(_RecognisedMixin, unittest.TestCase):
    """_claude_fail_result classifies claim kind, version and verdict words via review_classify."""

    def _dispatched_claim(self, version=1, **changes):
        claim = {'state': 'DISPATCHED', 'executor_task': EXECUTOR, 'pr': PR,
                 'head_sha': HEAD, 'version': version, 'updated_at': OLD}
        return _apply(claim, changes)

    def test_recognised_formal_and_security_claims_return_held_result(self):
        event_id = review_result.verdict_event_id(
            SETTLE_TASK, SETTLE_RUN, HEAD, 1, 'REVIEW_FAIL', 5)
        for version, changes in ((1, {}), (91, {'review_kind': 'security'})):
            with self.subTest(version=version):
                claim = self._dispatched_claim(version=version, **changes)
                task = _settle_task(claim)
                result = review_result._claude_fail_result(
                    task, claim, _claude_fail_comment(version=version),
                    head=HEAD, version=version, event_id=event_id)
                self.assertIsNotNone(result)
                self.assertEqual(result['verdict'], 'FAIL')
                self.assertEqual(result['comment_id'], 5)
                self.assertEqual(result['event_id'], event_id)

    def test_non_qualifying_comment_returns_none(self):
        claim = self._dispatched_claim()
        task = _settle_task(claim)
        event_id = review_result.verdict_event_id(
            SETTLE_TASK, SETTLE_RUN, HEAD, 1, 'REVIEW_FAIL', 5)
        self.assertIsNone(review_result._claude_fail_result(
            task, claim, _pass_comment(), head=HEAD, version=1, event_id=event_id))

    def test_ruling_claim_returns_none(self):
        # main: _claude_fail_result read no claim kind; now a ruling returns None.
        claim = _ruling(2, state='DISPATCHED', review_result=_DROP)
        self.assert_recognised(claim, 'ruling')
        task = _settle_task(claim)
        event_id = review_result.verdict_event_id(
            SETTLE_TASK, SETTLE_RUN, HEAD, 2, 'REVIEW_FAIL', 5)
        self.assertIsNone(review_result._claude_fail_result(
            task, claim, _claude_fail_comment(version=2),
            head=HEAD, version=2, event_id=event_id))

    def test_unknown_claim_builds_no_result(self):
        # main: _claude_fail_result read no claim kind or version and returned a dict.
        event_id = review_result.verdict_event_id(
            SETTLE_TASK, SETTLE_RUN, HEAD, 1, 'REVIEW_FAIL', 5)
        for name, changes in UNKNOWN_SHAPES:
            with self.subTest(name=name):
                claim = _apply(self._dispatched_claim(), dict(changes))
                self.assert_unknown(claim)
                task = _settle_task(claim)
                self.assertIsNone(review_result._claude_fail_result(
                    task, claim, _claude_fail_comment(),
                    head=HEAD, version=1, event_id=event_id))

    def test_dict_subclass_claim_matches_plain_dictionary(self):
        plain = self._dispatched_claim()
        wrapped = _ClaimMapping(self._dispatched_claim())
        event_id = review_result.verdict_event_id(
            SETTLE_TASK, SETTLE_RUN, HEAD, 1, 'REVIEW_FAIL', 5)
        comment = _claude_fail_comment()
        self.assertEqual(
            review_result._claude_fail_result(
                _settle_task(wrapped), wrapped, comment,
                head=HEAD, version=1, event_id=event_id),
            review_result._claude_fail_result(
                _settle_task(plain), plain, comment,
                head=HEAD, version=1, event_id=event_id))


class HoldClaudeFailTests(_RecognisedMixin, unittest.TestCase):
    """_hold_claude_fail classifies claim kind and version via review_classify."""

    class _MemoryStore:
        def __init__(self, task):
            self.task = dict(task, record_sha256='synthetic-sha')
            self.calls = []

        def get(self, task_id):
            return self.task

        def compare_and_update(self, task_id, **kwargs):
            self.calls.append((task_id, kwargs))
            return {'record_sha256': 'synthetic-sha-2'}

    def _dispatched_claim(self, version=1, **changes):
        claim = {'state': 'DISPATCHED', 'executor_task': EXECUTOR, 'pr': PR,
                 'head_sha': HEAD, 'version': version, 'updated_at': OLD}
        return _apply(claim, changes)

    def test_ruling_claim_is_skipped_without_writing(self):
        ruling = _ruling(2, state='DISPATCHED', review_result=_DROP)
        self.assert_recognised(ruling, 'ruling')
        store = self._MemoryStore(_settle_task(ruling))
        event_id = review_result.verdict_event_id(
            SETTLE_TASK, SETTLE_RUN, HEAD, 2, 'REVIEW_FAIL', 5)
        review_result._hold_claude_fail(
            store, SETTLE_TASK, executor_task=EXECUTOR, pr_number=PR,
            version=2, kind='formal', comment=_claude_fail_comment(version=2),
            event_id=event_id)
        self.assertEqual(store.calls, [])

    def test_unknown_claim_on_same_head_does_not_stop_recognised_claim(self):
        recognised = self._dispatched_claim(version=1)
        unknown = _apply(self._dispatched_claim(version=1),
                         {'purpose': 'future_purpose'})
        self.assert_unknown(unknown)
        store = self._MemoryStore(_settle_task(recognised, unknown))
        event_id = review_result.verdict_event_id(
            SETTLE_TASK, SETTLE_RUN, HEAD, 1, 'REVIEW_FAIL', 5)
        review_result._hold_claude_fail(
            store, SETTLE_TASK, executor_task=EXECUTOR, pr_number=PR,
            version=1, kind='formal', comment=_claude_fail_comment(),
            event_id=event_id)
        self.assertEqual(len(store.calls), 1)
        change = store.calls[0][1]['review_comment_result']
        self.assertEqual(change['result']['verdict'], 'FAIL')

    def test_dict_subclass_claim_matches_plain_dictionary(self):
        event_id = review_result.verdict_event_id(
            SETTLE_TASK, SETTLE_RUN, HEAD, 1, 'REVIEW_FAIL', 5)
        comment = _claude_fail_comment()
        plain = self._dispatched_claim()
        wrapped = _ClaimMapping(self._dispatched_claim())
        plain_store = self._MemoryStore(_settle_task(plain))
        wrapped_store = self._MemoryStore(_settle_task(wrapped))
        review_result._hold_claude_fail(
            plain_store, SETTLE_TASK, executor_task=EXECUTOR, pr_number=PR,
            version=1, kind='formal', comment=comment, event_id=event_id)
        review_result._hold_claude_fail(
            wrapped_store, SETTLE_TASK, executor_task=EXECUTOR, pr_number=PR,
            version=1, kind='formal', comment=comment, event_id=event_id)
        self.assertEqual(len(wrapped_store.calls), 1)
        self.assertEqual(
            wrapped_store.calls[0][1]['review_comment_result']['result']['verdict'],
            plain_store.calls[0][1]['review_comment_result']['result']['verdict'])


class GuardTests(unittest.TestCase):
    def test_the_migrated_readers_read_no_kind_version_or_word_directly(self):
        source = Path(review_result.__file__).read_text(encoding='utf-8')
        found = scan_source(source)
        for name in ('diagnosis_review_body', '_comment_result_text',
                     '_claim_for', '_completed_claim_result',
                     '_settle_candidate', '_settle_unknown_claim',
                     '_comment_verdict', '_claude_fail_result',
                     '_hold_claude_fail'):
            self.assertNotIn(name, found)


if __name__ == '__main__':
    unittest.main()
