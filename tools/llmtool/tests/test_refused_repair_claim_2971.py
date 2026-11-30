"""#2971: a repair claim refused before launch stays usable on a newer verdict.

task repair writes the claim, the delegate refuses before launch, and the claim
stays CLAIMED. A repair of the same head on a newer verdict replays that claim
and adds no second counted attempt.
"""

import hashlib
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import review_repair, task_submission_cli
from llmtool.errors import LLMToolError

import review_trust_fixture
import worker_policy_fixture
from test_repair_replay_rca_2722 import (
    HD_FAMILY,
    HD_REF,
    SLUG,
    _D6TempTaskStore,
    _high_debug_entry,
    _prior_run_record,
    _root_record,
)
from test_review_repair import EXECUTOR, HEAD, PR, TASK, _comment

_DEBUG_REFS = {'high_debug_task': TASK, 'high_debug_ref': HD_REF,
               'high_debug_family': HD_FAMILY}
_FIRST_COMMENT, _NEWER_COMMENT = 9, 10


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _record_pm(args, *, store, task_id, input_stream, return_record):
    """Store what record-pm stores for the runtime's own repair continuation."""
    value = json.loads(input_stream.read())
    assignment = json.loads(value['response'])['developer_assignment']
    return store.put({
        'task_id': task_id, 'run_id': '8' * 32, 'state': 'PM_RESPONDED',
        'request': value['request'], 'response': value['response'],
        'pm_assignment': {'schema_version': 1, **assignment},
        'pm_provenance': {'pm_native_session_id': args.pm_session_id,
                          'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False},
        'developer': None, 'completion': None,
    })


def _recorder(**request):
    return review_repair._record_repair_task(**request, record_pm=_record_pm)


class RefusedRepairClaim2971Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # The original run and three earlier runs on this D6: the next delegate
        # needs a confirmed High Debug, although the root holds no repair claim.
        prior = [_prior_run_record(f'{n:032x}', created_at=f'2026-10-27T0{n}:00:00Z')
                 for n in range(1, 4)]
        self.store = _D6TempTaskStore(self.temp.name, [_root_record(), *prior])
        self.comments = [_comment(comment_id=_FIRST_COMMENT, version=1)]
        self.dispatched = []
        runtime = patch.object(review_repair.shutil, 'which', return_value='/usr/bin/codex')
        runtime.start()
        self.addCleanup(runtime.stop)
        worker_policy_fixture.install(self)

    def _repair(self, **kwargs):
        registration = SimpleNamespace(
            task_id=EXECUTOR, root='/registered/d6', common_dir='/tmp/git',
            branch='feat/task', result_sha=HEAD, source_sha=HEAD)
        snapshot = SimpleNamespace(
            head=HEAD, root='/registered/d6', common_dir='/tmp/git', branch='feat/task')

        def fake_agy_delegate(args, *, store):
            self.dispatched.append(args)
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
            return review_repair.repair_review(
                store=self.store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                github_get=lambda _path: list(self.comments),
                current_head=lambda _task, _executor: HEAD,
                repair_task_recorder=_recorder, **kwargs)

    def _claims(self):
        return self.store.get(TASK)['review_repair_claims']

    def _refused_before_launch(self):
        """Step 1: the claim is written, then the delegate refuses before launch."""
        with self.assertRaises(LLMToolError) as caught:
            self._repair()
        self.assertEqual(str(caught.exception), 'DELEGATE_HIGH_DEBUG_TASK_REQUIRED')
        claims = self._claims()
        self.assertEqual([(claim['attempt'], claim['version'], claim['state'])
                          for claim in claims], [(1, 1, 'CLAIMED')])
        self.assertIsNone(self.store.get(claims[0]['repair_task_id'])['developer'])
        self.assertEqual(self.dispatched, [])
        return claims[0]

    def _confirm_debug_and_add_newer_verdict(self, finding=None):
        """Step 2: High Debug confirms the cause and the head gets a newer FAIL."""
        record = self.store.get(TASK)
        entry, event = _high_debug_entry()
        newer = _comment(comment_id=_NEWER_COMMENT, version=2)
        if finding is not None:
            newer = dict(newer, body=newer['body'].replace(
                'Finding: address the reported issue', finding))
        first_review = record['review_dispatch_claim'][0]
        newer_review = dict(first_review, version=2, review_result=dict(
            first_review['review_result'], review_text=newer['body']))
        self.store.compare_and_update(
            TASK, expected={}, high_debug=[entry],
            completion_events=record['completion_events'] + [event],
            review_dispatch_claim=[first_review, newer_review])
        self.comments.append(newer)

    def _assert_head_refused(self, claim):
        with self.assertRaises(LLMToolError) as caught:
            self._repair(**_DEBUG_REFS)
        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_HEAD_ALREADY_CLAIMED')
        self.assertEqual(self._claims(), [claim])
        self.assertEqual(self.dispatched, [])

    def test_newer_verdict_with_debug_references_replays_the_refused_claim(self):
        claim = self._refused_before_launch()
        self._confirm_debug_and_add_newer_verdict()

        result = self._repair(**_DEBUG_REFS)   # step 3

        self.assertTrue(result['replayed'])
        self.assertEqual(result['repair_task_id'], claim['repair_task_id'])
        self.assertEqual(result['attempt'], 1)
        self.assertEqual(result['next_action'], 'review-dispatch --version 3')
        self.assertEqual(self._claims(), [dict(claim, state='DISPATCHED')])
        self.assertEqual(len(self.dispatched), 1)
        args = self.dispatched[0]
        self.assertEqual(args.task_id, claim['repair_task_id'])
        self.assertEqual(args.high_debug_task, TASK)
        self.assertEqual(args.high_debug_ref, HD_REF)
        self.assertEqual(args.high_debug_family, HD_FAMILY)
        # The Developer gets the verdict the claim and its repair Task are bound to.
        self.assertEqual(args.repair_packet['version'], 1)
        self.assertEqual(args.repair_packet['verdict_comment_id'], _FIRST_COMMENT)
        self.assertEqual(hashlib.sha256(json.dumps(
            args.repair_packet, ensure_ascii=True, sort_keys=True,
            separators=(',', ':')).encode('utf-8')).hexdigest(), claim['packet_sha256'])

    def test_newer_verdict_without_debug_references_keeps_the_claim_replayable(self):
        claim = self._refused_before_launch()
        self._confirm_debug_and_add_newer_verdict()

        with self.assertRaises(LLMToolError) as caught:
            self._repair()
        self.assertEqual(str(caught.exception), 'DELEGATE_HIGH_DEBUG_TASK_REQUIRED')
        self.assertEqual(self._claims(), [claim])
        self.assertEqual(self.dispatched, [])

        self._repair(**_DEBUG_REFS)
        self.assertEqual(self._claims(), [dict(claim, state='DISPATCHED')])
        self.assertEqual(len(self.dispatched), 1)

    def _assert_not_blocking(self, claim):
        with self.assertRaises(LLMToolError) as caught:
            self._repair(**_DEBUG_REFS)
        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_NO_BLOCKING_FINDING')
        self.assertEqual(self._claims(), [claim])
        self.assertEqual(self.dispatched, [])

    def test_newer_verdict_without_a_blocking_finding_is_not_replayed(self):
        claim = self._refused_before_launch()
        self._confirm_debug_and_add_newer_verdict(
            'Finding: F1 [Low] a note\nFinding: F2 [Advisory] another note')

        self._assert_not_blocking(claim)

    def test_newer_verdict_with_its_blocking_finding_withdrawn_is_not_replayed(self):
        claim = self._refused_before_launch()
        self._confirm_debug_and_add_newer_verdict('Finding: F1 [High] a disputed issue')
        self.store.compare_and_update(TASK, expected={}, review_disputes=[{
            'finding_id': 'F1', 'pr': PR, 'head_sha': HEAD, 'review_version': 2,
            'state': 'RULED', 'ruling': {'outcome': 'WITHDRAWN', 'head_sha': HEAD},
        }])

        self._assert_not_blocking(claim)

    def test_newer_verdict_with_another_blocking_finding_replays_the_claim(self):
        claim = self._refused_before_launch()
        self._confirm_debug_and_add_newer_verdict('Finding: F2 [High] a different issue')

        self._repair(**_DEBUG_REFS)

        self.assertEqual(self._claims(), [dict(claim, state='DISPATCHED')])
        self.assertEqual(len(self.dispatched), 1)
        self.assertEqual(self.dispatched[0].repair_packet['version'], 1)

    def test_replayed_claim_carries_its_bound_root_cause(self):
        claim = self._refused_before_launch()
        self._confirm_debug_and_add_newer_verdict()
        digest = self.store.get(TASK)['high_debug'][0]['report_sha256']
        bound = dict(claim, high_debug_report_sha256=digest)
        self.store.compare_and_update(TASK, expected={}, review_repair_claims=[bound])

        self._repair()

        self.assertEqual(self._claims(), [dict(bound, state='DISPATCHED')])
        self.assertEqual(self.dispatched[0].repair_packet['high_debug_report_sha256'], digest)

    def test_a_repair_task_with_a_developer_is_not_replayed(self):
        claim = self._refused_before_launch()
        self._confirm_debug_and_add_newer_verdict()
        repair = self.store.get(claim['repair_task_id'])
        self.store.put(dict(repair, developer={'state': 'DEVELOPER_DISPATCHING'}))

        self._assert_head_refused(claim)

    def test_an_edited_claim_verdict_is_not_replayed(self):
        claim = self._refused_before_launch()
        self._confirm_debug_and_add_newer_verdict()
        self.comments[0] = dict(
            self.comments[0], body=self.comments[0]['body'] + 'Edited afterwards.\n',
            updated_at='2026-10-27T02:00:00Z')

        self._assert_head_refused(claim)

    def test_a_second_live_claim_on_the_head_is_not_replayed(self):
        claim = self._refused_before_launch()
        self._confirm_debug_and_add_newer_verdict()
        other = dict(claim, version=3, attempt=2, state='DISPATCHED',
                     repair_task_id='7' * 32)
        self.store.compare_and_update(TASK, expected={}, review_repair_claims=[claim, other])

        with self.assertRaises(LLMToolError) as caught:
            self._repair(**_DEBUG_REFS)

        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_HEAD_ALREADY_CLAIMED')
        self.assertEqual(self._claims(), [claim, other])
        self.assertEqual(self.dispatched, [])

    def test_auto_repair_does_not_replay_on_a_newer_verdict(self):
        claim = self._refused_before_launch()
        self._confirm_debug_and_add_newer_verdict()

        with self.assertRaises(LLMToolError) as caught:
            self._repair(auto=True, **_DEBUG_REFS)

        self.assertEqual(caught.exception.review_repair_code, 'REVIEW_REPAIR_PM_REQUIRED')
        self.assertEqual(self._claims(), [claim])
        self.assertEqual(self.dispatched, [])


if __name__ == '__main__':
    unittest.main()
