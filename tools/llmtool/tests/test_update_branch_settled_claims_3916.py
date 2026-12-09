"""#3916: a settled DISPATCHED review repair claim no longer blocks ``task update-branch``.

What runs for real: run_task_update_branch, the claim scan, the settled-claim
reading and review_repair's no-change retry reading (task_advance's
derive_repair_state). What is injected: an in-memory Task store and a fake
``gh`` runner, as in the #3215 tests. No network, no real ``gh``.

Test data (Owner #763 A): SHA digests of fixed prose only.
"""

import hashlib
import json
import unittest

try:
    import test_task_update_branch_3215 as base
except ImportError:
    from tests import test_task_update_branch_3215 as base

from llmtool import task_update_branch

PR = base.PR
OLD_HEAD = base.OLD_HEAD
NEW_HEAD = base.NEW_HEAD
EARLIER_HEAD = hashlib.sha1(b'update branch fixture earlier head').hexdigest()
TASK_A = base.TASK_A
REPAIR_A = base.REPAIR_A
REPAIR_B = base.REPAIR_B


def _claim(state, repair_task_id, head):
    return {'pr': PR, 'state': state, 'repair_task_id': repair_task_id,
            'head_sha': head, 'version': 1, 'attempt': 1}


def _no_change_repair(task_id):
    return {'task_id': task_id, 'state': 'PM_RESPONDED',
            'developer': {'state': 'BLOCKED', 'error_code': 'CLAUDE_NO_CHANGES'}}


def _running_repair(task_id):
    return {'task_id': task_id, 'state': 'PM_RESPONDED',
            'developer': {'state': 'DEVELOPER_DISPATCHING'}}


def _responded_repair(task_id):
    return {'task_id': task_id, 'state': 'PM_RESPONDED',
            'developer': {'state': 'DEVELOPER_RESPONDED',
                          'diff': 'diff --git a/x b/x\n'}}


def _store(claims, repairs, published_head=OLD_HEAD):
    records = {TASK_A: base._published_task(review_repair_claims=claims)}
    records[TASK_A]['published_pr'] = {'pr': PR, 'head_sha': published_head}
    for record in repairs:
        records[record['task_id']] = record
    return base.FakeStore(records)


class SettledDispatchedClaimTests(unittest.TestCase):
    def _assert_updates(self, store):
        gh = base.FakeGh()
        status, lines = base._run(store, gh)
        self.assertEqual(status, 0, lines)
        self.assertEqual(json.loads(lines[0])['code'], 'UPDATE_BRANCH_OK')
        self.assertEqual(len(gh.update_calls()), 1)
        self.assertEqual(store.writes(), [])

    def _assert_refused(self, store, expected):
        gh = base.FakeGh()
        status, lines = base._run(store, gh)
        self.assertEqual(status, 1)
        result = json.loads(lines[0])
        self.assertEqual(result['code'], 'UPDATE_BRANCH_REPAIR_IN_FLIGHT')
        self.assertEqual([item['repair_task_id'] for item in result['in_flight']], expected)
        self.assertEqual(gh.calls, [])
        self.assertEqual(store.writes(), [])

    def test_claims_at_superseded_heads_and_a_no_change_claim_at_the_head_update(self):
        # The PR 3888 shape: earlier repairs at older heads (published, so the
        # head moved on) and a no-change repair at the current head.
        store = _store(
            [_claim('DISPATCHED', REPAIR_A, EARLIER_HEAD),
             _claim('DISPATCHED', REPAIR_B, OLD_HEAD)],
            [_responded_repair(REPAIR_A), _no_change_repair(REPAIR_B)])
        self._assert_updates(store)

    def test_a_running_repair_at_the_published_head_still_refuses(self):
        store = _store([_claim('DISPATCHED', REPAIR_A, OLD_HEAD)],
                       [_running_repair(REPAIR_A)])
        self._assert_refused(store, [REPAIR_A])

    def test_a_responded_unpublished_repair_at_the_published_head_still_refuses(self):
        store = _store([_claim('DISPATCHED', REPAIR_A, OLD_HEAD)],
                       [_responded_repair(REPAIR_A)])
        self._assert_refused(store, [REPAIR_A])

    def test_claimed_and_unknown_claims_refuse_even_at_a_superseded_head(self):
        for state in ('CLAIMED', 'UNKNOWN'):
            with self.subTest(state=state):
                store = _store([_claim(state, REPAIR_A, EARLIER_HEAD)],
                               [_no_change_repair(REPAIR_A)])
                self._assert_refused(store, [REPAIR_A])

    def test_read_doubt_keeps_the_claim_in_flight(self):
        cases = {
            'repair Task missing': _store(
                [_claim('DISPATCHED', REPAIR_A, OLD_HEAD)], []),
            'published head malformed': _store(
                [_claim('DISPATCHED', REPAIR_A, EARLIER_HEAD)],
                [_running_repair(REPAIR_A)], published_head='not-a-sha'),
            'claim head malformed': _store(
                [_claim('DISPATCHED', REPAIR_A, 'not-a-sha')],
                [_running_repair(REPAIR_A)]),
        }
        for name, store in cases.items():
            with self.subTest(case=name):
                self._assert_refused(store, [REPAIR_A])

    def test_a_published_record_of_another_pr_does_not_settle(self):
        store = _store([_claim('DISPATCHED', REPAIR_A, EARLIER_HEAD)],
                       [_running_repair(REPAIR_A)])
        store.records[TASK_A]['published_pr'] = {'pr': PR + 1, 'head_sha': OLD_HEAD}
        self._assert_refused(store, [REPAIR_A])

    def test_only_unsettled_claims_are_listed(self):
        store = _store(
            [_claim('DISPATCHED', REPAIR_A, EARLIER_HEAD),
             _claim('DISPATCHED', REPAIR_B, OLD_HEAD)],
            [_running_repair(REPAIR_A), _running_repair(REPAIR_B)])
        self._assert_refused(store, [REPAIR_B])

    def test_in_flight_claims_reads_only(self):
        store = _store([_claim('DISPATCHED', REPAIR_A, OLD_HEAD)],
                       [_no_change_repair(REPAIR_A)])
        live, _related = task_update_branch.scan_pr_tasks(store, PR)
        self.assertEqual(task_update_branch.in_flight_claims(store, PR, live), [])
        self.assertEqual(store.writes(), [])


if __name__ == '__main__':
    unittest.main()
