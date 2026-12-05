"""#2680: three review_repair readers take kinds and versions from review_classify.

The claim-bound-packet reader (_claim_bound_packet), the no-code-finding reader
(_no_code_finding) and the stale-retry-head-claim reader
(_stale_retry_head_claim) no longer read a claim's purpose, kind or version
themselves. Each test shows either that a claim review_classify recognises
(formal, security or ruling, with a version) gives the result it gave before,
or that a claim it answers unknown for builds no result and does not change the
result built from other, recognised claims.

The claims and packets are synthetic shapes; no test holds a credential-shaped
string. No test runs a provider, Git or the network: the GitHub read and the
repair Task read are replaced by in-test functions.
"""

import hashlib
import json
import unittest
from unittest.mock import patch

from llmtool import review_repair
from llmtool.errors import LLMToolError


HEAD = 'a' * 40
OTHER_HEAD = 'c' * 40
REPAIR_TASK = '2' * 32
OTHER_REPAIR_TASK = '3' * 32


# ------------------------------------------------------------ _no_code_finding

def _review_claim(**changes):
    claim = {'pr': 7, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED'}
    claim.update(changes)
    return claim


def _no_code_packet(**changes):
    packet = {'pr': 7, 'failed_head': HEAD, 'version': 1, 'findings_count': 0}
    packet.update(changes)
    return packet


def _ruling_claim(**changes):
    claim = {'purpose': 'dispute_ruling', 'pr': 7, 'head_sha': HEAD, 'version': 1,
             'state': 'COMPLETED', 'reviewer': 'claude-reviewer',
             'dispute': {'pr': 7, 'finding_id': 'F1', 'head_sha': HEAD,
                         'review_version': 1, 'dispute_text_sha256': '0123456789abcdef' * 4}}
    claim.update(changes)
    return claim


class NoCodeFindingRecognisedTests(unittest.TestCase):
    """A recognised claim gives the result it gave before."""

    def _no_code(self, claims, packet=None):
        return review_repair._no_code_finding(
            {'review_dispatch_claim': claims}, packet or _no_code_packet())

    def test_formal_claim_without_kind_key_counts(self):
        self.assertTrue(self._no_code([_review_claim()]))

    def test_formal_claim_with_kind_key_counts(self):
        self.assertTrue(self._no_code([_review_claim(review_kind='formal')]))

    def test_security_claim_counts_at_its_own_version(self):
        packet = _no_code_packet(version=95)
        self.assertTrue(self._no_code([_review_claim(review_kind='security', version=95)],
                                      packet))

    def test_single_dict_claim_counts(self):
        self.assertTrue(review_repair._no_code_finding(
            {'review_dispatch_claim': _review_claim()}, _no_code_packet()))

    def test_ruling_claim_never_counts(self):
        self.assertFalse(self._no_code([_ruling_claim()]))

    def test_other_state_pr_head_version_or_count_does_not_count(self):
        cases = {
            'dispatched': ([_review_claim(state='DISPATCHED')], _no_code_packet()),
            'other pr': ([_review_claim(pr=8)], _no_code_packet()),
            'other head': ([_review_claim(head_sha=OTHER_HEAD)], _no_code_packet()),
            'other version': ([_review_claim(version=2)], _no_code_packet()),
            'findings counted': ([_review_claim()], _no_code_packet(findings_count=1)),
        }
        for name, (claims, packet) in cases.items():
            with self.subTest(name):
                self.assertFalse(self._no_code(claims, packet))


class NoCodeFindingUnknownTests(unittest.TestCase):
    """A claim review_classify answers unknown for is skipped by itself."""

    UNKNOWN_CLAIMS = {
        # Before #2680 these two counted as formal (True); now skipped.
        'review_kind other': _review_claim(review_kind='other'),
        'unkinded version 91': _review_claim(version=91),
        # These two gave no result before either (a purpose key was dropped,
        # a string version never equalled the packet version).
        'broken purpose': _review_claim(purpose='other'),
        'version a string': _review_claim(version='1'),
    }

    def _packet_for(self, claim):
        version = claim.get('version')
        return _no_code_packet(version=version if type(version) is int else 1)

    def test_an_unknown_claim_alone_gives_no_result(self):
        for name, claim in self.UNKNOWN_CLAIMS.items():
            with self.subTest(name):
                self.assertFalse(review_repair._no_code_finding(
                    {'review_dispatch_claim': [claim]}, self._packet_for(claim)))

    def test_an_unknown_claim_does_not_change_a_recognised_match(self):
        for name, claim in self.UNKNOWN_CLAIMS.items():
            with self.subTest(name):
                packet = _no_code_packet()
                for claims in ([claim, _review_claim()], [_review_claim(), claim]):
                    self.assertTrue(review_repair._no_code_finding(
                        {'review_dispatch_claim': claims}, packet))
                self.assertFalse(review_repair._no_code_finding(
                    {'review_dispatch_claim': [claim, _review_claim(state='DISPATCHED')]},
                    packet))

    def test_a_packet_version_classified_unknown_matches_no_claim(self):
        # Before #2680 a bool True equalled a claim version 1 (True); now False.
        for value in (True, 0, 1.0, '1', None, 10000):
            with self.subTest(value=value):
                self.assertFalse(review_repair._no_code_finding(
                    {'review_dispatch_claim': [_review_claim()]},
                    _no_code_packet(version=value)))


# ---------------------------------------------------- _stale_retry_head_claim

def _repair_claim(**changes):
    claim = {'pr': 7, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED',
             'repair_task_id': REPAIR_TASK}
    claim.update(changes)
    return claim


class StaleRetryHeadClaimClassifyTests(unittest.TestCase):
    def _stale(self, attempts, version=2):
        with patch.object(review_repair, '_repair_retry_admitted',
                          return_value=True) as admitted:
            result = review_repair._stale_retry_head_claim(
                object(), attempts, 7, HEAD, version)
        return result, admitted

    def test_recognised_older_claim_is_retried_as_before(self):
        for version in (1, 2, 89):
            with self.subTest(version=version):
                claim = _repair_claim(version=version)
                result, admitted = self._stale([claim], version=version + 1)
                self.assertIs(result, claim)
                admitted.assert_called_once()

    def test_recognised_same_or_newer_claim_is_not_retried(self):
        for claim_version, version in ((2, 2), (3, 2)):
            with self.subTest(claim_version=claim_version):
                result, _admitted = self._stale(
                    [_repair_claim(version=claim_version)], version=version)
                self.assertIsNone(result)

    def test_unknown_claim_is_never_retried(self):
        # Before #2680 the first three were returned for retry (the bool
        # version was refused before too); now each is None, and the repair
        # Task is not even read.
        cases = {
            'unkinded version 91': (_repair_claim(version=91), 92),
            'review_kind other': (_repair_claim(review_kind='other'), 2),
            'purpose key': (_repair_claim(purpose='other'), 2),
            'bool version': (_repair_claim(version=True), 2),
        }
        for name, (claim, version) in cases.items():
            with self.subTest(name):
                result, admitted = self._stale([claim], version=version)
                self.assertIsNone(result)
                admitted.assert_not_called()

    def test_an_unknown_claim_of_another_head_does_not_change_the_retry(self):
        claim = _repair_claim()
        other = _repair_claim(head_sha=OTHER_HEAD, version=91,
                              repair_task_id=OTHER_REPAIR_TASK)
        for attempts in ([other, claim], [claim, other]):
            result, _admitted = self._stale(attempts)
            self.assertIs(result, claim)

    def test_a_finished_unknown_claim_does_not_change_the_retry(self):
        claim = _repair_claim()
        finished = _repair_claim(version=91, state='FAILED',
                                 repair_task_id=OTHER_REPAIR_TASK)
        result, _admitted = self._stale([finished, claim])
        self.assertIs(result, claim)

    def test_a_live_unknown_claim_of_the_head_still_counts_as_live(self):
        # Liveness is read from the claim state, not its kind or version: a
        # head with two live claims is not retried, as before #2680.
        claim = _repair_claim()
        live_unknown = _repair_claim(version=91, state='CLAIMED',
                                     repair_task_id=OTHER_REPAIR_TASK)
        result, admitted = self._stale([live_unknown, claim])
        self.assertIsNone(result)
        admitted.assert_not_called()


# -------------------------------------------------------- _claim_bound_packet

OLD_BODY = 'header one\nheader two\nFinding: F1 [High] tools/x.py:1 off by one\n'


def _bound_packet(version=1):
    return {'task': 'task-under-test', 'pr': 7, 'executor_task': 'd6-under-test',
            'failed_head': HEAD, 'version': version, 'verdict_comment_id': 9,
            'findings_count': 1, 'reviewer_text_excerpt_untrusted_data': OLD_BODY}


def _digest(packet):
    return hashlib.sha256(json.dumps(
        packet, ensure_ascii=True, sort_keys=True,
        separators=(',', ':')).encode('utf-8')).hexdigest()


def _bound_claim(packet, **changes):
    claim = {'pr': 7, 'head_sha': HEAD, 'version': packet['version'],
             'state': 'CLAIMED', 'repair_task_id': REPAIR_TASK,
             'comment_id': packet['verdict_comment_id'],
             'packet_sha256': _digest(packet)}
    claim.update(changes)
    return claim


class ClaimBoundPacketClassifyTests(unittest.TestCase):
    def _bound(self, claim, packet):
        calls = []

        def failed_event(task, *, executor_task, pr_number, github_get,
                         body_holder=None, body_out=None, version=None):
            calls.append(version)
            body_holder.append(OLD_BODY)
            return dict(packet), {'event_id': 'event-under-test'}

        with patch.object(review_repair, '_failed_event', side_effect=failed_event):
            try:
                result = review_repair._claim_bound_packet(
                    {}, claim, OLD_BODY, executor_task='d6-under-test', pr_number=7,
                    github_get=None)
            except LLMToolError as exc:
                return exc.review_repair_code, calls
        return result, calls

    def test_recognised_claim_replays_its_own_packet_as_before(self):
        for version in (1, 2, 90):
            with self.subTest(version=version):
                packet = _bound_packet(version)
                result, calls = self._bound(_bound_claim(packet), packet)
                self.assertEqual(result, packet)
                self.assertEqual(calls, [version])

    def test_recognised_claim_with_another_packet_version_refuses_as_before(self):
        packet = _bound_packet(2)
        claim = _bound_claim(_bound_packet(1))
        result, calls = self._bound(claim, packet)
        self.assertEqual(result, 'REPAIR_HEAD_ALREADY_CLAIMED')
        self.assertEqual(calls, [1])

    def test_unknown_claim_refuses_before_any_read(self):
        # Before #2680 every case except 'no version' replayed the packet ('no
        # version' was refused after the comment read); now each is refused
        # and no verdict comment is read.
        cases = {
            'unkinded version 91': 91,
            'unkinded version 95': 95,
        }
        for name, version in cases.items():
            with self.subTest(name):
                packet = _bound_packet(version)
                result, calls = self._bound(_bound_claim(packet), packet)
                self.assertEqual(result, 'REPAIR_HEAD_ALREADY_CLAIMED')
                self.assertEqual(calls, [])
        for name, changes in {'review_kind other': {'review_kind': 'other'},
                              'purpose key': {'purpose': 'other'},
                              'no version': {'version': None}}.items():
            with self.subTest(name):
                packet = _bound_packet(1)
                result, calls = self._bound(_bound_claim(packet, **changes), packet)
                self.assertEqual(result, 'REPAIR_HEAD_ALREADY_CLAIMED')
                self.assertEqual(calls, [])

    def test_a_packet_version_classified_unknown_refuses(self):
        # Before #2680 a bool True equalled the claim version 1 and replayed.
        packet = _bound_packet(1)
        claim = _bound_claim(packet)
        broken = dict(packet, version=True)
        claim['packet_sha256'] = _digest(broken)
        result, calls = self._bound(claim, broken)
        self.assertEqual(result, 'REPAIR_HEAD_ALREADY_CLAIMED')
        self.assertEqual(calls, [1])


if __name__ == '__main__':
    unittest.main()
