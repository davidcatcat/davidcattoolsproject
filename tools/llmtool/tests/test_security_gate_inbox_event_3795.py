"""#3795: a persisted security REVIEWER event is an inbox record, not a verdict.

Task ffde2fe3 (PR 3803) stopped REVIEW_SECURITY_UNKNOWN at head 71390447 although
its bound security claim v91 recorded PASS: the TaskStore keeps the security
REVIEWER event with only its inbox state (PENDING, PM_CONSUMED or ACKED) and no
outcome, and the gate read that state as an unknown verdict. Every head with a
security review was refused at the formal-dispatch and merge gates.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import task_advance  # noqa: E402

try:
    from tests.test_security_gate_ruling_comment_2087 import HEAD, _fake_github
except ImportError:
    from test_security_gate_ruling_comment_2087 import HEAD, _fake_github

UNKNOWN = 'MERGE_SECURITY_REVIEW_UNKNOWN'
NOT_PASS = 'MERGE_SECURITY_REVIEW_NOT_PASS'


def security_claim(verdict, version=91, state='COMPLETED'):
    return {'pr': 17, 'head_sha': HEAD, 'version': version, 'review_kind': 'security',
            'state': state, 'review_result': {'verdict': verdict, 'head': HEAD}}


def inbox_event(state='PENDING', **changes):
    # The shape stored on ffde2fe3: no outcome, no version, inbox state only.
    event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': None,
             'review_kind': 'security', 'state': state,
             'event_id': 'e' * 32, 'session_id': 'secreview-' + 'e' * 32}
    event.update(changes)
    return event


def gate(claims, events):
    return task_advance._merge_security_claim(
        {'review_dispatch_claim': claims}, 17, HEAD, events,
        github_get=_fake_github([])[1])


class InboxEventTests(unittest.TestCase):
    def test_pass_claim_with_inbox_event_passes_in_every_inbox_state(self):
        for state in ('PENDING', 'PM_CONSUMED', 'ACKED'):
            with self.subTest(state=state):
                self.assertIsNone(gate([security_claim('PASS')], [inbox_event(state)]))

    def test_inbox_event_without_a_pass_claim_still_fails_closed(self):
        self.assertEqual(gate([], [inbox_event()]), UNKNOWN)

    def test_non_pass_claim_still_refuses(self):
        for verdict, code in (('FIX', NOT_PASS), ('FAIL', NOT_PASS), ('MAYBE', UNKNOWN)):
            with self.subTest(verdict=verdict):
                self.assertEqual(gate([security_claim(verdict)], [inbox_event()]), code)

    def test_earlier_fix_and_later_pass_at_other_heads_do_not_matter(self):
        other = dict(security_claim('FIX', version=91), head_sha='b' * 40)
        self.assertIsNone(gate([other, security_claim('PASS', version=92)], [inbox_event()]))

    def test_an_event_with_an_outcome_is_still_read(self):
        claims = [security_claim('PASS')]
        self.assertEqual(gate(claims, [inbox_event(outcome='REVIEW_FAIL')]), NOT_PASS)
        self.assertIsNone(gate(claims, [inbox_event(outcome='REVIEW_PASS')]))

    def test_an_event_in_another_state_still_fails_closed(self):
        self.assertEqual(gate([security_claim('PASS')], [inbox_event('OTHER')]), UNKNOWN)

    def test_incomplete_claim_still_refuses(self):
        self.assertEqual(gate([security_claim('PASS', state='DISPATCHED')], [inbox_event()]),
                         NOT_PASS)


if __name__ == '__main__':
    unittest.main()
