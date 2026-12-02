"""#2971: a repair refused before launch must not strand its head.

Three steps: a repair writes attempt N as CLAIMED, the delegate refuses before
launch (High Debug reference missing), and a later repair of the same head on a
newer verdict, now with valid High Debug references, must replay that claim.
It must not refuse REPAIR_HEAD_ALREADY_CLAIMED, and it must not count a second
attempt for the same head.
"""

import unittest

from llmtool.errors import LLMToolError

import review_trust_fixture
import test_repair_replay_rca_2722 as _replay
from test_repair_replay_rca_2722 import HD_FAMILY, HD_REF, TASK
from test_review_repair import HEAD

OLD_VERSION = 4
NEW_VERSION = 5


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


class RefusedRepairClaim2971Tests(unittest.TestCase):
    """Reuse the #2722 replay harness, but not its test methods."""

    setUp = _replay.RepairReplayRca2722Tests.setUp
    tearDown = _replay.RepairReplayRca2722Tests.tearDown
    _recorder = staticmethod(_replay.RepairReplayRca2722Tests._recorder)
    _seed_debug_required_replay = _replay.RepairReplayRca2722Tests._seed_debug_required_replay
    _run_through_delegate = _replay.RepairReplayRca2722Tests._run_through_delegate

    def _claims(self):
        return self.store.get(TASK)['review_repair_claims']

    def _newer_verdict(self):
        """A later formal verdict of the same head: only the review version moves."""
        root = self.store.get(TASK)
        dispatch_claims = root['review_dispatch_claim']
        dispatch_claims[0]['version'] = NEW_VERSION
        self.store.compare_and_update(
            TASK, expected={'record_sha256': root['record_sha256']},
            review_dispatch_claim=dispatch_claims)

    def _refuse_before_launch(self):
        """Steps 1 and 2: claim CLAIMED, then the delegate refuses before launch."""
        repair_id = self._seed_debug_required_replay()
        dispatched = []
        with self.assertRaises(LLMToolError) as caught:
            self._run_through_delegate(dispatched=dispatched, review_version=OLD_VERSION)
        self.assertEqual(str(caught.exception), 'DELEGATE_HIGH_DEBUG_TASK_REQUIRED')
        self.assertIs(getattr(caught.exception, 'prelaunch_refusal', None), True)
        self.assertEqual(dispatched, [])
        claims = self._claims()
        self.assertEqual([claim['state'] for claim in claims], ['CLAIMED'])
        self.assertEqual(claims[0]['version'], OLD_VERSION)
        self.assertIsNone(self.store.get(repair_id)['developer'])
        return repair_id

    def test_newer_verdict_with_valid_debug_replays_the_refused_claim(self):
        repair_id = self._refuse_before_launch()
        self._newer_verdict()

        result, dispatched = self._run_through_delegate(
            high_debug_task=TASK, high_debug_ref=HD_REF, high_debug_family=HD_FAMILY,
            review_version=NEW_VERSION)

        self.assertTrue(result['replayed'])
        self.assertEqual(result['repair_task_id'], repair_id)
        self.assertEqual(result['attempt'], 4)
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(dispatched[0].task_id, repair_id)
        self.assertEqual(dispatched[0].high_debug_task, TASK)
        self.assertEqual(dispatched[0].high_debug_ref, HD_REF)
        self.assertEqual(dispatched[0].high_debug_family, HD_FAMILY)
        # No second counted attempt for the head; the one claim only moved on.
        claims = self._claims()
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]['repair_task_id'], repair_id)
        self.assertEqual(claims[0]['attempt'], 4)
        self.assertEqual(claims[0]['state'], 'DISPATCHED')

    def test_newer_verdict_still_needs_the_high_debug_references(self):
        # The gate is the delegate's and is unchanged: no reference, no launch,
        # and the claim stays CLAIMED so a corrected call can still replay it.
        self._refuse_before_launch()
        self._newer_verdict()

        dispatched = []
        with self.assertRaises(LLMToolError) as caught:
            self._run_through_delegate(dispatched=dispatched, review_version=NEW_VERSION)
        self.assertEqual(str(caught.exception), 'DELEGATE_HIGH_DEBUG_TASK_REQUIRED')
        self.assertEqual(dispatched, [])
        self.assertEqual([claim['state'] for claim in self._claims()], ['CLAIMED'])

        result, dispatched = self._run_through_delegate(
            high_debug_task=TASK, high_debug_ref=HD_REF, high_debug_family=HD_FAMILY,
            review_version=NEW_VERSION)
        self.assertTrue(result['replayed'])
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(len(self._claims()), 1)

    def test_dispatched_claim_on_the_head_still_refuses_a_newer_verdict(self):
        # Only a claim that never reached a Developer is replayed; a claim that
        # was dispatched keeps the duplicate-claim refusal and its count.
        self._seed_debug_required_replay()
        root = self.store.get(TASK)
        claims = root['review_repair_claims']
        claims[0]['state'] = 'DISPATCHED'
        self.store.compare_and_update(
            TASK, expected={'record_sha256': root['record_sha256']},
            review_repair_claims=claims)
        self._newer_verdict()

        dispatched = []
        with self.assertRaises(LLMToolError) as caught:
            self._run_through_delegate(
                dispatched=dispatched, review_version=NEW_VERSION,
                high_debug_task=TASK, high_debug_ref=HD_REF, high_debug_family=HD_FAMILY)
        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_HEAD_ALREADY_CLAIMED')
        self.assertEqual(dispatched, [])
        self.assertEqual([claim['state'] for claim in self._claims()], ['DISPATCHED'])

    def test_claim_whose_repair_task_has_a_developer_is_not_replayed(self):
        repair_id = self._refuse_before_launch()
        self.store.compare_and_update(
            repair_id, expected={'task_id': repair_id},
            developer={'provider_profile': 'agy', 'state': 'DEVELOPER_DISPATCHING'})
        self._newer_verdict()

        dispatched = []
        with self.assertRaises(LLMToolError) as caught:
            self._run_through_delegate(
                dispatched=dispatched, review_version=NEW_VERSION,
                high_debug_task=TASK, high_debug_ref=HD_REF, high_debug_family=HD_FAMILY)
        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_HEAD_ALREADY_CLAIMED')
        self.assertEqual(dispatched, [])
        self.assertEqual(len(self._claims()), 1)

    def test_helper_replays_only_one_never_delegated_claim(self):
        from llmtool import review_repair
        pr = _replay.PR
        repair_id = self._seed_debug_required_replay()
        attempts = self._claims()
        found = review_repair._undelegated_head_claim(self.store, attempts, pr, HEAD)
        self.assertEqual(found['repair_task_id'], repair_id)
        # Another head, another PR, or two live claims on the head: no replay.
        self.assertIsNone(review_repair._undelegated_head_claim(
            self.store, attempts, pr, 'f' * 40))
        self.assertIsNone(review_repair._undelegated_head_claim(
            self.store, attempts, pr + 1, HEAD))
        twin = dict(attempts[0], repair_task_id='7' * 32, attempt=5, version=NEW_VERSION)
        self.assertIsNone(review_repair._undelegated_head_claim(
            self.store, attempts + [twin], pr, HEAD))
        # A repair Task that cannot be read is a doubt, not a replay.
        lost = [dict(attempts[0], repair_task_id='6' * 32)]
        self.assertIsNone(review_repair._undelegated_head_claim(self.store, lost, pr, HEAD))


if __name__ == '__main__':
    unittest.main()
