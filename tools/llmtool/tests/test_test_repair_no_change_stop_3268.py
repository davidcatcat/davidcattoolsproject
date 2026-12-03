"""#3268: a no-change answer to a test repair is not retried automatically.

The remote test failure handler serves the EC2 path (through decide) and the
CI failure path. A DISPATCHED test repair whose run derived BLOCKED used to
answer REPAIR_RETRY, and every retry made a new counted '-ec2' claim. It now
stops with one fixed code and opens no claim, while UNAVAILABLE,
OUTPUT_REJECTED, UNKNOWN, START_FAILED and the running states keep their
current handling. The review repair path is unchanged.

The records hold only synthetic hashes and failure text.
"""
import unittest
from unittest.mock import patch

from llmtool import task_advance

import test_task_advance as advance_fixture

HEAD = advance_fixture.HEAD
PR = advance_fixture.PR
REPAIR = '3' * 32
STOP = task_advance.TEST_REPAIR_NO_CHANGE_STOP


def setUpModule():
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()


def _claim(*, family='pr-17-ec2', repair_state=None):
    claim = {
        'executor_task': 'executor-1', 'pr': 17, 'head_sha': HEAD,
        'version': 1, 'attempt': 1, 'family': family, 'state': 'DISPATCHED',
        'repair_task_id': REPAIR, 'comment_id': (None if family.endswith('-ec2') else 9),
        'packet_sha256': 'f' * 64, 'claimed_at': '2026-12-03T00:00:00Z',
    }
    if repair_state is not None:
        claim['repair_state'] = repair_state
    return claim


def _blocked_repair():
    return {'task_id': REPAIR, 'developer': {
        'provider_profile': 'claude', 'state': 'BLOCKED',
        'error_code': 'CLAUDE_NO_CHANGES', 'artifact': None,
        'artifact_sha256': None, 'execution': None}}


def _failed_ec2_record(claim):
    receipt = advance_fixture.remote_receipt(
        advance_fixture.base_record(), result='FAIL',
        excerpt='FAIL: test_example\nAssertionError: synthetic failure')
    return advance_fixture.base_record(
        review_repair_claims=[claim], remote_test_receipts=[receipt])


class _Store:
    def __init__(self, record, repair):
        self.record = record
        self.repair = repair
        self.writes = 0

    def get(self, task_id):
        return self.repair if task_id == REPAIR else self.record

    def compare_and_update(self, *_args, **_kwargs):
        self.writes += 1


class TestRepairNoChangeStopTests(unittest.TestCase):
    def test_ec2_fail_with_blocked_test_repair_stops_without_a_claim(self):
        claim = _claim(repair_state='BLOCKED')
        record = _failed_ec2_record(_claim())
        related = {'events': [], 'repair_claims': [claim]}
        self.assertEqual(task_advance.decide(record, advance_fixture.d6(), PR, related),
                         STOP)
        self.assertEqual(task_advance._remote_fail_action(related, HEAD), STOP)
        # A pre-split test claim has no verdict comment id either.
        legacy = {'head_sha': HEAD, 'state': 'DISPATCHED', 'repair_state': 'BLOCKED'}
        self.assertEqual(
            task_advance._remote_fail_action({'repair_claims': [legacy]}, HEAD), STOP)

        store = _Store(record, _blocked_repair())
        repairs = []
        with patch.object(task_advance, '_d6_snapshot', return_value=advance_fixture.d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=record['task_id'], store=store, pr_number=17, cwd='/repo/task',
                repair_review_call=lambda **kwargs: repairs.append(kwargs),
                github_get=lambda _path: [])
        self.assertEqual(result['step'], STOP)
        self.assertEqual(result['codes'], [STOP])
        self.assertEqual(result['next'], STOP)
        self.assertIsNone(result['result'])
        self.assertEqual(repairs, [])
        self.assertEqual(store.writes, 0)
        self.assertEqual(store.record['review_repair_claims'], [_claim()])

    def test_ci_fail_with_blocked_test_repair_stops_without_a_claim(self):
        related = {'events': [], 'repair_claims': [_claim(repair_state='BLOCKED')]}
        repairs = []
        routed = task_advance._route_ci_failure(
            store=None, record=advance_fixture.base_record(), task_id='1' * 32,
            executor_task='executor-1', number=17, d6=advance_fixture.d6(),
            related=related,
            run={'name': 'check (Linux 3.14)', 'id': 5, 'conclusion': 'failure'},
            fail_code='LINUX_CI_FAILED',
            github_get=lambda _path: self.fail('no GitHub read is needed'),
            repair_review_call=lambda **kwargs: repairs.append(kwargs))
        self.assertEqual(routed, (STOP, [STOP], None))
        self.assertEqual(repairs, [])

    def test_other_test_repair_states_keep_their_current_actions(self):
        expected = (
            ('UNAVAILABLE', 'REPAIR_RETRY'),
            ('OUTPUT_REJECTED', 'REPAIR_RETRY'),
            ('UNKNOWN', 'REPAIR_OUTCOME_UNKNOWN'),
            ('START_FAILED', 'DEVELOPER_START_FAILED'),
            ('RUNNING', 'WAITING_REPAIR'),
            ('PENDING', 'WAITING_REPAIR'),
            ('RECORD_UNAVAILABLE', 'DEVELOPER_ATTENTION'),
            ('RESPONDED', 'PUBLISH'),
        )
        for repair_state, action in expected:
            with self.subTest(repair_state=repair_state):
                related = {'events': [],
                           'repair_claims': [_claim(repair_state=repair_state)]}
                self.assertEqual(
                    task_advance._remote_fail_action(related, HEAD), action)

    def test_review_family_blocked_still_retries(self):
        review_claim = {'pr': 17, 'head_sha': HEAD, 'version': 1,
                        'state': 'DISPATCHED'}
        record = advance_fixture.base_record(
            review_dispatch_claim=[review_claim], review_repair_claims=[_claim()])
        related = {
            'events': [{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                        'outcome': 'REVIEW_FAIL', 'findings_count': 1}],
            'repair_claims': [_claim(family='pr-17', repair_state='BLOCKED')],
        }
        self.assertEqual(task_advance.decide(record, advance_fixture.d6(), PR, related),
                         'REPAIR_RETRY')
        self.assertEqual(task_advance._remote_fail_action(related, HEAD), 'REPAIR_RETRY')


if __name__ == '__main__':
    unittest.main()
