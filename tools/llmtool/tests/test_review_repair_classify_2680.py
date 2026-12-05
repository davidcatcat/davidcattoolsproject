"""#2680 P1-4l / #2680 failed-event: review_repair readers take kind, version and outcome from review_classify.

The readers are ``review_repair._no_code_finding`` (the no-code-finding
reader), ``review_repair._claim_bound_packet`` (the claim-bound-packet reader),
``review_repair._stale_retry_head_claim`` (the stale-retry-head-claim reader)
and ``review_repair._failed_event`` (the failed-review-event reader). For a
claim review_classify recognises each behaves as before; a claim it answers
``unknown`` for builds no result and is skipped by itself, so it does not
change the result built from other, recognised claims (review finding F1 of PR
#3556).

No test here holds a credential-shaped string: the values are synthetic claim
shapes, review versions and finding lines only. Nothing runs a subprocess or
reads the network; the comment reader and the repair Task read are patched.
"""
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from llmtool import review_classify, review_repair
from llmtool.errors import LLMToolError

import test_review_classify_guard_2680 as guard


HEAD = 'a' * 40
OTHER_HEAD = 'c' * 40
TEXT_HASH = '0123456789abcdef' * 4


class _DictSubclass(dict):
    """A claim that is a dict subclass, not exactly a dict (#3566 F1)."""


def _ruling(**changes):
    item = {'purpose': 'dispute_ruling', 'pr': 7, 'head_sha': HEAD,
            'reviewer': 'claude-reviewer', 'version': 1,
            'dispute': {'pr': 7, 'finding_id': 'F1', 'head_sha': HEAD,
                        'review_version': 1, 'dispute_text_sha256': TEXT_HASH}}
    item.update(changes)
    return item


# Claim shapes review_classify answers 'unknown' for (kind or version), each
# with the PR, head and state the readers match on.
def _unknown_claims(**common):
    shapes = {
        'review_kind other': {'review_kind': 'other', 'version': 1},
        'unkinded version 95': {'version': 95},
        'unkinded string version': {'version': '1'},
        'unkinded bool version': {'version': True},
        'formal key, version 0': {'review_kind': 'formal', 'version': 0},
        'formal key, version 10000': {'review_kind': 'formal', 'version': 10000},
        'purpose other': {'purpose': 'future_purpose', 'version': 1},
    }
    for name, shape in shapes.items():
        claim = dict(common)
        claim.update(shape)
        yield name, claim


class ClassifierAnswersTest(unittest.TestCase):
    def test_the_unknown_shapes_are_unknown(self):
        for name, claim in _unknown_claims(pr=7, head_sha=HEAD):
            with self.subTest(name):
                self.assertEqual(review_classify.classify_item_version(claim),
                                 review_classify.UNKNOWN)


# ------------------------------------------------------------ _no_code_finding

def _packet(**changes):
    packet = {'pr': 7, 'failed_head': HEAD, 'version': 1, 'findings_count': 0}
    packet.update(changes)
    return packet


def _completed(**changes):
    claim = {'pr': 7, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED'}
    claim.update(changes)
    return claim


class NoCodeFindingTest(unittest.TestCase):
    def _task(self, *claims):
        return {'review_dispatch_claim': list(claims)}

    def test_recognised_claims_behave_as_before(self):
        cases = (
            ('unkinded formal v1', _completed(), _packet(), True),
            ('formal key v1', _completed(review_kind='formal'), _packet(), True),
            ('formal key v95', _completed(review_kind='formal', version=95),
             _packet(version=95), True),
            ('security key v95', _completed(review_kind='security', version=95),
             _packet(version=95), True),
            ('other version', _completed(version=2), _packet(), False),
            ('other head', _completed(head_sha=OTHER_HEAD), _packet(), False),
            ('other pr', _completed(pr=8), _packet(), False),
            ('not completed', _completed(state='DISPATCHED'), _packet(), False),
            ('findings counted', _completed(), _packet(findings_count=1), False),
            ('ruling claim', _ruling(state='COMPLETED'), _packet(), False),
        )
        for name, claim, packet, expected in cases:
            with self.subTest(name):
                self.assertIs(review_repair._no_code_finding(self._task(claim), packet),
                              expected)

    def test_a_single_dict_claim_field_is_read(self):
        self.assertTrue(review_repair._no_code_finding(
            {'review_dispatch_claim': _completed()}, _packet()))

    def test_an_unknown_claim_builds_no_result(self):
        # Old result: True for every shape here without a purpose key whose
        # version equals the packet's (the reader had no kind test; a purpose
        # key was already skipped); new result: False for all.
        for name, claim in _unknown_claims(pr=7, head_sha=HEAD, state='COMPLETED'):
            with self.subTest(name):
                packet = _packet(version=claim['version'])
                self.assertFalse(review_repair._no_code_finding(self._task(claim), packet))

    def test_an_unknown_claim_does_not_change_a_recognised_match(self):
        for name, claim in _unknown_claims(pr=7, head_sha=HEAD, state='COMPLETED'):
            with self.subTest(name):
                self.assertTrue(review_repair._no_code_finding(
                    self._task(claim, _completed()), _packet()))
                self.assertTrue(review_repair._no_code_finding(
                    self._task(_completed(), claim), _packet()))
                self.assertFalse(review_repair._no_code_finding(
                    self._task(claim, _completed(state='DISPATCHED')), _packet()))

    def test_an_unknown_packet_version_matches_no_claim(self):
        # Old result: True when a claim carried the same value; new: False.
        for value in (True, 0, 10000, '1', None):
            with self.subTest(value=value):
                claim = _completed(review_kind='formal', version=value)
                self.assertFalse(review_repair._no_code_finding(
                    self._task(claim, _completed()), _packet(version=value)))
        packet = _packet()
        del packet['version']
        self.assertFalse(review_repair._no_code_finding(self._task(_completed()), packet))

    def test_a_dict_subclass_claim_in_a_list_behaves_as_before(self):
        # Review finding F1 of PR #3566: a recognised claim that is a dict
        # subclass inside a list is read exactly as a plain dict claim, with no
        # shape check added by the reader.
        for claim in (_completed(), _DictSubclass(_completed())):
            with self.subTest(type=type(claim).__name__):
                self.assertTrue(review_repair._no_code_finding(
                    self._task(claim), _packet()))
        for claim in (_completed(state='DISPATCHED'),
                      _DictSubclass(_completed(state='DISPATCHED'))):
            with self.subTest(type=type(claim).__name__, state='DISPATCHED'):
                self.assertFalse(review_repair._no_code_finding(
                    self._task(claim), _packet()))


# ----------------------------------------------------- _stale_retry_head_claim

def _live(**changes):
    claim = {'pr': 7, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED',
             'repair_task_id': '2' * 32}
    claim.update(changes)
    return claim


class StaleRetryHeadClaimTest(unittest.TestCase):
    def _call(self, attempts, version=2, admitted=True):
        with patch.object(review_repair, '_repair_retry_admitted',
                          return_value=admitted) as retry:
            result = review_repair._stale_retry_head_claim(object(), attempts, 7, HEAD, version)
        return result, retry

    def test_recognised_claims_behave_as_before(self):
        claim = _live()
        result, retry = self._call([claim])
        self.assertIs(result, claim)
        retry.assert_called_once()
        self.assertIs(retry.call_args[0][1], claim)
        cases = {
            'same version': ([_live()], 1, True),
            'newer claim': ([_live(version=3)], 2, True),
            'claimed': ([_live(state='CLAIMED')], 2, True),
            'unknown state': ([_live(state='UNKNOWN')], 2, True),
            'two recognised live': ([_live(), _live(repair_task_id='3' * 32)], 2, True),
            'other head': ([_live(head_sha=OTHER_HEAD)], 2, True),
            'other pr': ([_live(pr=8)], 2, True),
            'non-int newer version': ([_live()], '2', True),
            'run not ended without a change': ([_live()], 2, False),
        }
        for name, (attempts, version, admitted) in cases.items():
            with self.subTest(name):
                self.assertIsNone(self._call(attempts, version, admitted)[0])

    def test_a_recognised_claim_with_a_formal_key_is_returned(self):
        claim = _live(review_kind='formal', version=95)
        self.assertIs(self._call([claim], version=96)[0], claim)

    def test_an_unknown_claim_alone_is_not_returned(self):
        # Old result: an int version below the newer one (unkinded 95, formal
        # key 0, bool True, review_kind other at 1) was returned; new: None.
        for name, claim in _unknown_claims(pr=7, head_sha=HEAD, state='DISPATCHED',
                                           repair_task_id='2' * 32):
            with self.subTest(name):
                result, retry = self._call([claim], version=10 ** 5)
                self.assertIsNone(result)
                retry.assert_not_called()

    def test_finding_f1_an_unknown_live_claim_does_not_stop_a_recognised_one(self):
        # Review finding F1 of PR #3556: a separate recognised claim on the same
        # head is still returned. Old result: None (two live claims); new: the
        # recognised claim.
        for state in ('CLAIMED', 'DISPATCHED', 'UNKNOWN'):
            for name, unknown in _unknown_claims(pr=7, head_sha=HEAD, state=state,
                                                 repair_task_id='3' * 32):
                recognised = _live()
                for attempts in ([unknown, recognised], [recognised, unknown]):
                    with self.subTest(name, state=state, first=attempts[0] is unknown):
                        result, retry = self._call(attempts)
                        self.assertIs(result, recognised)
                        retry.assert_called_once()
                        self.assertIs(retry.call_args[0][1], recognised)

    def test_an_unknown_claim_does_not_admit_an_unsuitable_recognised_one(self):
        for name, unknown in _unknown_claims(pr=7, head_sha=HEAD, state='DISPATCHED',
                                             repair_task_id='3' * 32):
            with self.subTest(name):
                self.assertIsNone(self._call([unknown, _live(state='CLAIMED')])[0])
                self.assertIsNone(self._call([unknown, _live(version=2)])[0])
                self.assertIsNone(self._call(
                    [unknown, _live(), _live(repair_task_id='4' * 32)])[0])

    def test_a_dict_subclass_claim_in_a_list_behaves_as_before(self):
        # Review finding F1 of PR #3566: a recognised claim that is a dict
        # subclass inside a list is returned exactly as a plain dict claim,
        # with no shape check added by the reader.
        for claim in (_live(), _DictSubclass(_live())):
            with self.subTest(type=type(claim).__name__):
                result, retry = self._call([claim])
                self.assertIs(result, claim)
                retry.assert_called_once()
                self.assertIs(retry.call_args[0][1], claim)
        self.assertIsNone(self._call([_DictSubclass(_live(state='CLAIMED'))])[0])


# --------------------------------------------------------- _claim_bound_packet

FINDING = 'Finding: F1 [High] tools/x.py:1 off by one'
OLD_BODY = 'marker\nVerdict: FAIL | Version: v1\n' + FINDING + '\n'


def _digest(packet):
    return hashlib.sha256(json.dumps(
        packet, ensure_ascii=True, sort_keys=True,
        separators=(',', ':')).encode('utf-8')).hexdigest()


def _bound_packet(version=1):
    return {'task': 'b' * 32, 'pr': 7, 'executor_task': 'd6', 'failed_head': HEAD,
            'version': version, 'verdict_comment_id': 9, 'findings_count': 1,
            'reviewer_text_excerpt_untrusted_data': OLD_BODY}


def _repair_claim(packet, **changes):
    claim = {'executor_task': 'd6', 'pr': 7, 'head_sha': HEAD, 'version': packet['version'],
             'attempt': 1, 'family': 'pr-7', 'state': 'CLAIMED',
             'repair_task_id': '2' * 32, 'comment_id': 9,
             'packet_sha256': _digest(packet)}
    claim.update(changes)
    return claim


class ClaimBoundPacketTest(unittest.TestCase):
    def _call(self, claim, packet, newer_body=FINDING + '\n'):
        def failed_event(task, *, executor_task, pr_number, github_get, body_holder=None,
                         body_out=None, version=None):
            body_holder.append(OLD_BODY)
            return dict(packet), {'event_id': 'e'}

        with patch.object(review_repair, '_failed_event',
                          side_effect=failed_event) as reader:
            try:
                result = review_repair._claim_bound_packet(
                    {}, claim, 'h1\nh2\n' + newer_body, executor_task='d6', pr_number=7,
                    github_get=None)
            except LLMToolError as error:
                return error.review_repair_code, reader
        return result, reader

    def test_a_recognised_claim_gets_its_own_packet_as_before(self):
        for version in (1, 90):
            with self.subTest(version=version):
                packet = _bound_packet(version)
                result, reader = self._call(_repair_claim(packet), packet)
                self.assertEqual(result, packet)
                self.assertEqual(reader.call_args.kwargs['version'], version)

    def test_recognised_refusals_are_unchanged(self):
        packet = _bound_packet()
        cases = {
            'other head': _repair_claim(packet, head_sha=OTHER_HEAD),
            'other comment': _repair_claim(packet, comment_id=10),
            'other digest': _repair_claim(packet, packet_sha256=_digest({'other': 1})),
        }
        for name, claim in cases.items():
            with self.subTest(name):
                self.assertEqual(self._call(claim, packet)[0], 'REPAIR_HEAD_ALREADY_CLAIMED')
        code, _reader = self._call(_repair_claim(packet), packet,
                                   newer_body='Finding: F2 [High] tools/y.py:2 new\n')
        self.assertEqual(code, 'REPAIR_HEAD_ALREADY_CLAIMED')

    def test_an_unknown_claim_version_refuses_before_any_read(self):
        # Old result: a claim at unkinded version 95, or with the bool version
        # True (equal to 1), could get a packet; new: refused, and the comment
        # reader is not called.
        packet = _bound_packet()
        for value in (95, True, '1', None, 0, 10000):
            with self.subTest(value=value):
                code, reader = self._call(_repair_claim(packet, version=value), packet)
                self.assertEqual(code, 'REPAIR_HEAD_ALREADY_CLAIMED')
                reader.assert_not_called()

    def test_an_unknown_or_differing_packet_version_refuses(self):
        for value in (True, 2, 0, '1'):
            with self.subTest(value=value):
                packet = _bound_packet(value)
                claim = _repair_claim(_bound_packet(), packet_sha256=_digest(packet))
                code, reader = self._call(claim, packet)
                self.assertEqual(code, 'REPAIR_HEAD_ALREADY_CLAIMED')
                reader.assert_called_once()


# --------------------------------------------------------------- _failed_event

TASK_ID = 'a' * 32
RUN_ID = 'b' * 32
CONTRACT = 'd' * 64
EVENT_ID = 'e' * 32


def _event_claim(**changes):
    claim = {'executor_task': 'd6', 'pr': 7, 'head_sha': HEAD, 'version': 1,
             'state': 'COMPLETED'}
    claim.update(changes)
    return claim


def _fail_comment(version=1, status='FAIL', comment_id=9):
    marker = 'FIX' if status == 'FAIL' else status
    lines = [
        f'<!-- activity: type=review_verdict actor=Claude target=PM status={marker} -->',
        f'Verdict: {status} | Version: v{version} | HEAD: {HEAD}',
    ]
    if status == 'PASS':
        lines.append('FORMAL SECURITY/FUNCTIONAL/QA ACCEPT')
        lines.append(
            f'LLMTOOL-REVIEW-BINDING v1 task={TASK_ID} run={RUN_ID} '
            f'contract={CONTRACT} head={HEAD}')
    else:
        lines.append(FINDING)
    return {'id': comment_id, 'body': '\n'.join(lines) + '\n',
            'created_at': '2026-10-27T01:00:00Z',
            'updated_at': '2026-10-27T01:00:00Z'}


class FailedEventTest(unittest.TestCase):
    def _task(self, claims):
        return {
            'task_id': TASK_ID,
            'run_id': RUN_ID,
            'task_binding': {'contract_digest': CONTRACT},
            'developer': {'provider_profile': 'agy', 'model': 'gemini-test'},
            'review_dispatch_claim': claims,
            'completion_events': [{
                'event_id': EVENT_ID, 'source': 'REVIEWER', 'state': 'PENDING',
                'source_sha': HEAD, 'session_id': 'review-' + EVENT_ID,
                'received_at': '2026-10-27T01:01:00Z',
            }],
        }

    def _call(self, claims, comments=None, version=None):
        if comments is None:
            comments = [_fail_comment()]
        return review_repair._failed_event(
            self._task(claims), executor_task='d6', pr_number=7,
            github_get=lambda _path: comments, version=version)

    def _refused_code(self, claims, comments=None, version=None):
        with self.assertRaises(LLMToolError) as caught:
            self._call(claims, comments=comments, version=version)
        return caught.exception.review_repair_code

    def test_recognised_formal_claims_behave_as_before(self):
        for name, claims, comments, version, expected_ver in (
            ('unkinded v1', [_event_claim()], [_fail_comment(1)], None, 1),
            ('formal key v1', [_event_claim(review_kind='formal')], [_fail_comment(1)], None, 1),
            ('formal key v95', [_event_claim(review_kind='formal', version=95)],
             [_fail_comment(95)], None, 95),
            ('single dict field', _event_claim(), [_fail_comment(1)], None, 1),
            ('explicit version', [_event_claim(version=1), _event_claim(version=2)],
             [_fail_comment(1), _fail_comment(2, comment_id=10)], 1, 1),
        ):
            with self.subTest(name):
                packet, event = self._call(claims, comments=comments, version=version)
                self.assertEqual(packet['version'], expected_ver)
                self.assertEqual(packet['failed_head'], HEAD)
                self.assertEqual(event['event_id'], EVENT_ID)

    def test_non_fail_outcome_refuses(self):
        self.assertEqual(
            self._refused_code([_event_claim()], comments=[_fail_comment(1, status='PASS')]),
            'REVIEW_FAIL_EVENT_MISSING')

    def test_security_and_ruling_claims_are_never_taken_as_formal(self):
        # Old result: a security claim had no purpose key so it was taken as
        # formal; a ruling claim was skipped by 'purpose' not in item. New:
        # neither is ever taken as a formal failed review.
        security = _event_claim(review_kind='security', version=95)
        ruling = _ruling(executor_task='d6')
        for name, claim, comments in (
            ('security', security, [_fail_comment(95)]),
            ('ruling', ruling, [_fail_comment(1)]),
        ):
            with self.subTest(name):
                self.assertEqual(
                    self._refused_code([claim], comments=comments),
                    'REVIEW_FAIL_EVENT_MISSING')

    def test_unknown_claim_builds_no_result(self):
        # Old result: unkinded v95 and review_kind 'other' were taken as
        # formal. New: every unknown claim is skipped and refuses missing.
        for name, claim in _unknown_claims(executor_task='d6', pr=7, head_sha=HEAD,
                                           state='COMPLETED'):
            with self.subTest(name):
                ver = claim['version'] if type(claim.get('version')) is int and claim['version'] > 0 else 1
                self.assertEqual(
                    self._refused_code([claim], comments=[_fail_comment(ver)]),
                    'REVIEW_FAIL_EVENT_MISSING')

    def test_unknown_or_non_formal_claim_does_not_affect_recognised_formal_claim(self):
        formal = _event_claim(version=1)
        others = list(_unknown_claims(executor_task='d6', pr=7, head_sha=HEAD,
                                      state='COMPLETED'))
        others.append(('security v95', _event_claim(review_kind='security', version=95)))
        others.append(('ruling v1', _ruling(executor_task='d6')))
        for name, other in others:
            for claims in ([other, formal], [formal, other]):
                with self.subTest(name, first=claims[0] is other):
                    packet, _event = self._call(claims, comments=[_fail_comment(1)])
                    self.assertEqual(packet['version'], 1)
                    self.assertEqual(packet['verdict_comment_id'], 9)

    def test_dict_subclass_claim_gives_plain_dict_result(self):
        # Old result: type(item) is dict skipped every dict subclass claim
        # (refused REVIEW_FAIL_EVENT_MISSING). New: no shape check of its own,
        # so it gives the result review_classify gives for the plain dict,
        # whether passed in a list or as a single claim.
        for claims in ([_DictSubclass(_event_claim())],
                       _DictSubclass(_event_claim())):
            with self.subTest(single=not isinstance(claims, list)):
                packet, _event = self._call(claims)
                self.assertEqual(packet['version'], 1)
                self.assertEqual(packet['failed_head'], HEAD)
        for claims in ([_DictSubclass(_event_claim(review_kind='security', version=95))],
                       _DictSubclass(_event_claim(review_kind='security', version=95))):
            with self.subTest(kind='security', single=not isinstance(claims, list)):
                self.assertEqual(
                    self._refused_code(claims, comments=[_fail_comment(95)]),
                    'REVIEW_FAIL_EVENT_MISSING')


# ------------------------------------------------------------------- the guard

class GuardTest(unittest.TestCase):
    READERS = ('_claim_bound_packet', '_failed_event', '_no_code_finding',
               '_stale_retry_head_claim')

    def test_the_three_readers_read_no_kind_version_or_word_directly(self):
        path = Path(review_repair.__file__)
        found = guard.scan_source(path.read_text(encoding='utf-8'), str(path))
        for name in self.READERS:
            with self.subTest(name):
                self.assertNotIn(name, found)
                self.assertIn(('review_repair', name), guard.MIGRATED)
                self.assertNotIn(('review_repair', name), guard.BASELINE)
                self.assertNotIn(('review_repair', name), guard.EXCEPTIONS)


if __name__ == '__main__':
    unittest.main()
