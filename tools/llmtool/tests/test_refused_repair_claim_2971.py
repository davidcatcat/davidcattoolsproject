"""#2971: a repair refused before launch must not strand its head.

Three steps: a repair writes its attempt as CLAIMED, the delegate refuses before
launch (High Debug reference missing: it counts the D6's runs, the claim gate
counts claims), and a later repair of the same head on a newer verdict, now
with a confirmed diagnosis and valid High Debug references, must replay that claim.
It must not refuse REPAIR_HEAD_ALREADY_CLAIMED, and it must not count a second
attempt for the same head.

A claim is immutable and bound to the verdict it was made for, so the replay
carries that verdict's own packet (the delegate and task advance both check the
packet against the claim); the newer verdict only has to add no new finding.
"""

import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import review_repair, task_submission_cli
from llmtool.errors import LLMToolError

import review_trust_fixture
import test_repair_replay_rca_2722 as _replay
from test_repair_replay_rca_2722 import EXECUTOR, HD_FAMILY, HD_REF, SLUG, TASK
from test_review_repair import HEAD, PR, _comment

OLD_VERSION = 4
NEW_VERSION = 5
OLD_COMMENT_ID = 9
NEW_COMMENT_ID = 10
NEW_EVENT_ID = '5' * 32
EXTRA_FINDING = 'Finding: a different problem in another module\n'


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

    def _claims(self):
        return self.store.get(TASK)['review_repair_claims']

    def _stored_recorder(self, **request):
        """The runtime's recorder, but the repair Task is written to the store."""
        recorded = self._recorder(**request)
        record = {
            'task_id': recorded['task_id'], 'run_id': '8' * 32, 'developer': None,
            'pm_assignment': {
                'route': 'agy', 'risk': 'LOW', 'goal': 'Repair the issue.',
                'acceptance': recorded['pm_assignment']['acceptance']},
        }
        self.store.put(record)
        return record

    def _run(self, comments, *, dispatched=None, high_debug=False):
        """repair_review through the real delegate, with the given formal comments."""
        registration = SimpleNamespace(
            task_id=EXECUTOR, root='/registered/d6', common_dir='/tmp/git',
            branch='feat/task', result_sha=HEAD, source_sha=HEAD)
        snapshot = SimpleNamespace(
            head=HEAD, root='/registered/d6', common_dir='/tmp/git', branch='feat/task')
        dispatched = [] if dispatched is None else dispatched
        refs = (dict(high_debug_task=TASK, high_debug_ref=HD_REF,
                     high_debug_family=HD_FAMILY) if high_debug else {})

        def fake_agy_delegate(args, *, store):
            dispatched.append(args)
            return 0

        with patch.object(review_repair.worker_dispatch, 'evaluate',
                          return_value=SimpleNamespace(allowed=True)), \
             patch.object(review_repair.task_completion, 'read_d6_registration',
                          return_value=registration), \
             patch.object(review_repair.task_completion, 'collect_git_snapshot',
                          return_value=snapshot), \
             patch.object(task_submission_cli, '_delegate_d6_binding',
                          return_value=(registration, snapshot)), \
             patch.object(task_submission_cli, '_d6_unchanged_probe',
                          return_value=lambda _sha, write_paths=None: False), \
             patch.object(task_submission_cli.trust, 'load_trust',
                          return_value=SimpleNamespace(repository={'slug': SLUG})), \
             patch.object(task_submission_cli, 'run_task_agy_delegate',
                          side_effect=fake_agy_delegate), \
             patch.object(task_submission_cli, '_auto_direct_replacement',
                          side_effect=lambda args, _store: args):
            result = review_repair.repair_review(
                store=self.store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                github_get=lambda _path: list(comments),
                current_head=lambda _t, _e: HEAD,
                repair_task_recorder=self._stored_recorder, **refs)
        return result, dispatched

    def _old_comment(self):
        return _comment(version=OLD_VERSION, comment_id=OLD_COMMENT_ID)

    def _new_comment(self, *, extra_finding=''):
        comment = _comment(version=NEW_VERSION, comment_id=NEW_COMMENT_ID)
        return dict(comment, body=comment['body'] + extra_finding)

    def _seed_count_divergence(self):
        """The D6 holds four runs, but the Task's chain holds no review repair claim.

        The review gate counts claims (none, so a repair needs no root cause and
        is claimed as attempt 1), while the delegate counts the runs on the D6
        (four, so it requires a High Debug reference). That is the #2958 shape.
        No diagnosis is recorded yet: the gate has none to attach to the packet.
        """
        priors = [
            _replay._prior_run_record(f'{n:032x}', created_at=f'2026-10-27T0{n}:00:00Z')
            for n in range(1, 4)
        ]
        root = _replay._root_record()
        root['review_dispatch_claim'][0]['version'] = OLD_VERSION
        root['review_dispatch_claim'][0]['review_result']['review_text'] = (
            self._old_comment()['body'])
        self.store = _replay._D6TempTaskStore(self.temp.name, [root, *priors])

    def _refuse_before_launch(self):
        """Steps 1 and 2: claim attempt 1 CLAIMED, then the delegate refuses before launch."""
        self._seed_count_divergence()
        dispatched = []
        with self.assertRaises(LLMToolError) as caught:
            self._run([self._old_comment()], dispatched=dispatched)
        self.assertEqual(str(caught.exception), 'DELEGATE_HIGH_DEBUG_TASK_REQUIRED')
        self.assertIs(getattr(caught.exception, 'prelaunch_refusal', None), True)
        self.assertEqual(dispatched, [])
        claims = self._claims()
        self.assertEqual([claim['state'] for claim in claims], ['CLAIMED'])
        claim = claims[-1]
        self.assertEqual(claim['attempt'], 1)
        self.assertEqual(claim['version'], OLD_VERSION)
        self.assertEqual(claim['comment_id'], OLD_COMMENT_ID)
        # No diagnosis existed at the claim, so the claim binds none.
        self.assertNotIn('high_debug_report_sha256', claim)
        self.assertIsNone(self.store.get(claim['repair_task_id'])['developer'])
        return claim

    def _newer_verdict(self, *, extra_finding=''):
        """A later formal verdict of the same head, and the diagnosis recorded since.

        The verdict has its own review claim and event. The confirmed diagnosis
        (step 3, RCA_CONFIRMED) is recorded on the Task but is not a claim
        binding: the delegate still needs the High Debug references.
        """
        root = self.store.get(TASK)
        claims = root['review_dispatch_claim']
        newer = copy.deepcopy(claims[0])
        newer['version'] = NEW_VERSION
        newer['review_result']['review_text'] = self._new_comment(
            extra_finding=extra_finding)['body']
        events = root['completion_events']
        event = dict(next(item for item in events if item.get('source') == 'REVIEWER'),
                     event_id=NEW_EVENT_ID, session_id='review-' + NEW_EVENT_ID,
                     received_at='2026-10-27T05:30:00Z')
        entry, debug_event = _replay._high_debug_entry()
        self.store.compare_and_update(
            TASK, expected={'record_sha256': root['record_sha256']},
            review_dispatch_claim=claims + [newer],
            high_debug=[entry],
            completion_events=events + [event, debug_event])

    def test_newer_verdict_with_valid_debug_replays_the_refused_claim(self):
        claim = self._refuse_before_launch()
        self._newer_verdict()
        before = copy.deepcopy(self._claims())

        result, dispatched = self._run(
            [self._old_comment(), self._new_comment()], high_debug=True)

        self.assertTrue(result['replayed'])
        self.assertEqual(result['repair_task_id'], claim['repair_task_id'])
        self.assertEqual(result['attempt'], 1)
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(dispatched[0].task_id, claim['repair_task_id'])
        self.assertEqual(dispatched[0].high_debug_task, TASK)
        self.assertEqual(dispatched[0].high_debug_ref, HD_REF)
        self.assertEqual(dispatched[0].high_debug_family, HD_FAMILY)
        # The delegate got the packet of the claim's own verdict, the one its
        # version, comment ID and digest name (F1, F2), not the newer verdict's.
        packet = dispatched[0].repair_packet
        self.assertEqual(packet['version'], OLD_VERSION)
        self.assertEqual(packet['verdict_comment_id'], OLD_COMMENT_ID)
        # No second counted attempt for the head; the one claim only moved on,
        # and its version, comment ID and digests are untouched.
        claims = self._claims()
        self.assertEqual(len(claims), len(before))
        self.assertEqual(claims[-1]['state'], 'DISPATCHED')
        self.assertEqual({key: value for key, value in claims[-1].items() if key != 'state'},
                         {key: value for key, value in before[-1].items() if key != 'state'})
        self.assertEqual(claims[:-1], before[:-1])
        # The next review follows the newest verdict.
        self.assertEqual(result['next_action'], f'review-dispatch --version {NEW_VERSION + 1}')

    def test_newer_verdict_still_needs_the_high_debug_references(self):
        # The gate is the delegate's and is unchanged: no reference, no launch,
        # and the claim stays CLAIMED so a corrected call can still replay it.
        self._refuse_before_launch()
        self._newer_verdict()
        comments = [self._old_comment(), self._new_comment()]

        dispatched = []
        with self.assertRaises(LLMToolError) as caught:
            self._run(comments, dispatched=dispatched)
        self.assertEqual(str(caught.exception), 'DELEGATE_HIGH_DEBUG_TASK_REQUIRED')
        self.assertEqual(dispatched, [])
        self.assertEqual(self._claims()[-1]['state'], 'CLAIMED')
        self.assertEqual(len(self._claims()), 1)

        result, dispatched = self._run(comments, high_debug=True)
        self.assertTrue(result['replayed'])
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(len(self._claims()), 1)

    def test_newer_verdict_with_a_new_finding_is_not_replayed(self):
        # F3: a changed finding set must not run under the claim's diagnosis.
        self._refuse_before_launch()
        self._newer_verdict(extra_finding=EXTRA_FINDING)
        before = copy.deepcopy(self._claims())

        dispatched = []
        with self.assertRaises(LLMToolError) as caught:
            self._run([self._old_comment(), self._new_comment(extra_finding=EXTRA_FINDING)],
                      dispatched=dispatched, high_debug=True)
        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_HEAD_ALREADY_CLAIMED')
        self.assertEqual(dispatched, [])
        self.assertEqual(self._claims(), before)

    def test_claim_whose_verdict_cannot_be_rebuilt_is_not_replayed(self):
        # The claimed verdict's comment no longer matches the claim's digest.
        self._refuse_before_launch()
        self._newer_verdict()
        before = copy.deepcopy(self._claims())
        edited = dict(self._old_comment(), body=self._old_comment()['body'] +
                      'Finding: edited after the claim\n')

        dispatched = []
        with self.assertRaises(LLMToolError) as caught:
            self._run([edited, self._new_comment()], dispatched=dispatched, high_debug=True)
        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_HEAD_ALREADY_CLAIMED')
        self.assertEqual(dispatched, [])
        self.assertEqual(self._claims(), before)

    def test_dispatched_claim_on_the_head_still_refuses_a_newer_verdict(self):
        # Only a claim that never reached a Developer is replayed; a claim that
        # was dispatched keeps the duplicate-claim refusal and its count.
        self._refuse_before_launch()
        root = self.store.get(TASK)
        claims = root['review_repair_claims']
        claims[-1]['state'] = 'DISPATCHED'
        self.store.compare_and_update(
            TASK, expected={'record_sha256': root['record_sha256']},
            review_repair_claims=claims)
        self._newer_verdict()

        dispatched = []
        with self.assertRaises(LLMToolError) as caught:
            self._run([self._old_comment(), self._new_comment()],
                      dispatched=dispatched, high_debug=True)
        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_HEAD_ALREADY_CLAIMED')
        self.assertEqual(dispatched, [])
        self.assertEqual([claim['state'] for claim in self._claims()], ['DISPATCHED'])

    def test_claim_whose_repair_task_has_a_developer_is_not_replayed(self):
        claim = self._refuse_before_launch()
        self.store.compare_and_update(
            claim['repair_task_id'], expected={'task_id': claim['repair_task_id']},
            developer={'provider_profile': 'agy', 'state': 'DEVELOPER_DISPATCHING'})
        self._newer_verdict()

        dispatched = []
        with self.assertRaises(LLMToolError) as caught:
            self._run([self._old_comment(), self._new_comment()],
                      dispatched=dispatched, high_debug=True)
        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_HEAD_ALREADY_CLAIMED')
        self.assertEqual(dispatched, [])
        self.assertEqual(len(self._claims()), 1)

    def test_helper_replays_only_one_never_delegated_claim(self):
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
