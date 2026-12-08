"""#3801: a bound security claim never picks the advance step.

PR 3801 (Task c491d3e1) ended `task drive` at MAX_STEPS three times. Every
step re-recorded the v93 security PASS: decide() took the highest-version
claim at the head, which was the security claim (91 and up), and its REVIEWER
event carries no version, so the claim always looked unrecorded. No formal
review was ever dispatched, and once one was dispatched by hand (v4) the step
still chose v93, so its result could never be read either.
"""

import unittest

from llmtool import task_advance

try:
    from tests.test_task_advance import HEAD, PR, base_record, d6
except ImportError:
    from test_task_advance import HEAD, PR, base_record, d6

NUMBER = PR['number']


def security_claim(version=93, verdict='PASS'):
    return {'pr': NUMBER, 'head_sha': HEAD, 'version': version, 'state': 'COMPLETED',
            'review_kind': 'security', 'review_result': {'verdict': verdict}}


def formal_claim(version=4, state='COMPLETED'):
    return {'pr': NUMBER, 'head_sha': HEAD, 'version': version, 'state': state,
            'review_kind': 'formal'}


def security_event():
    # As stored on c491d3e1: a security REVIEWER event has no version.
    return {'source': 'REVIEWER', 'source_sha': HEAD, 'version': None,
            'review_kind': 'security', 'state': 'PENDING',
            'event_id': 'a' * 32, 'session_id': 'secreview-' + 'a' * 32}


def formal_event(version=4, outcome='REVIEW_PASS'):
    return {'source': 'REVIEWER', 'source_sha': HEAD, 'version': version,
            'outcome': outcome}


class SecurityClaimNeverPicksTheStepTests(unittest.TestCase):
    def test_security_claim_alone_is_not_the_head_claim(self):
        record = base_record(review_dispatch_claim=[security_claim()])
        self.assertIsNone(task_advance._head_review_claim(record, NUMBER, HEAD))
        self.assertIsNone(task_advance._head_record_claim(record, NUMBER, HEAD))

    def test_security_claim_alone_decides_like_no_claim(self):
        related = {'events': [security_event()], 'repair_claims': []}
        with_security = base_record(review_dispatch_claim=[security_claim()])
        without = base_record()
        want = task_advance.decide(without, d6(), PR, related)
        self.assertEqual(task_advance.decide(with_security, d6(), PR, related), want)
        self.assertNotEqual(want, 'RECORD_REVIEW_RESULT')

    def test_formal_claim_below_a_security_claim_is_chosen(self):
        formal = formal_claim()
        record = base_record(review_dispatch_claim=[
            security_claim(91, 'FIX'), security_claim(93), formal])
        self.assertIs(task_advance._head_review_claim(record, NUMBER, HEAD), formal)
        self.assertIs(task_advance._head_record_claim(record, NUMBER, HEAD), formal)

    def test_formal_result_is_read_past_the_security_claim(self):
        record = base_record(review_dispatch_claim=[security_claim(93), formal_claim()])
        pending = {'events': [security_event()], 'repair_claims': []}
        self.assertEqual(task_advance.decide(record, d6(), PR, pending),
                         'RECORD_REVIEW_RESULT')
        passed = {'events': [security_event(), formal_event()], 'repair_claims': []}
        self.assertEqual(task_advance.decide(record, d6(), PR, passed), 'RUN_TASK_COMPLETE')
        failed = {'events': [security_event(), formal_event(outcome='REVIEW_FAIL')],
                  'repair_claims': []}
        self.assertEqual(task_advance.decide(record, d6(), PR, failed), 'REPAIR_REVIEW')

    def test_running_formal_claim_is_still_awaited(self):
        record = base_record(review_dispatch_claim=[
            security_claim(93), formal_claim(state='CLAIMED')])
        self.assertEqual(task_advance.decide(record, d6(), PR, {'events': []}),
                         'REVIEW_OUTCOME_UNKNOWN')

    def test_formal_v1_after_security_review_is_recorded(self):
        # Tasks ccab3362, c9e0b44e, 94c4483a (2026-12-08): the security
        # REVIEWER event is stored with no version key at all. A formal v1
        # claim is then the sole counted claim, and the security event must
        # not stand in as its legacy first verdict.
        stored = {key: value for key, value in security_event().items()
                  if key != 'version'}
        for state in ('COMPLETED', 'DISPATCHED'):
            with self.subTest(state=state):
                record = base_record(review_dispatch_claim=[
                    security_claim(91), formal_claim(1, state)])
                pending = {'events': [stored], 'repair_claims': []}
                self.assertEqual(task_advance.decide(record, d6(), PR, pending),
                                 'RECORD_REVIEW_RESULT')
        record = base_record(review_dispatch_claim=[security_claim(91), formal_claim(1)])
        passed = {'events': [stored, formal_event(1)], 'repair_claims': []}
        self.assertEqual(task_advance.decide(record, d6(), PR, passed), 'RUN_TASK_COMPLETE')
        failed = {'events': [stored, formal_event(1, 'REVIEW_FAIL')], 'repair_claims': []}
        self.assertEqual(task_advance.decide(record, d6(), PR, failed), 'REPAIR_REVIEW')

    def test_legacy_versionless_event_still_serves_sole_v1(self):
        # #2782 is unchanged: a versionless event without a security kind is
        # still the sole v1 claim's legacy first verdict.
        record = base_record(review_dispatch_claim=[formal_claim(1)])
        legacy = {'source': 'REVIEWER', 'source_sha': HEAD, 'outcome': 'REVIEW_PASS'}
        related = {'events': [legacy], 'repair_claims': []}
        self.assertEqual(task_advance.decide(record, d6(), PR, related), 'RUN_TASK_COMPLETE')

    def test_security_claims_are_still_non_ruling_claims(self):
        # The merge gate and version naming keep reading security claims.
        claim = security_claim()
        record = base_record(review_dispatch_claim=[claim])
        self.assertEqual(task_advance._non_ruling_claims(record), [claim])
        self.assertTrue(task_advance._is_security_claim(claim))
        self.assertFalse(task_advance._is_security_claim(formal_claim()))


if __name__ == '__main__':
    unittest.main()
