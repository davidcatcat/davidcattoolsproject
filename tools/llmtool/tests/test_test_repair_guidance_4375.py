"""PM guidance on a test failure survives claim replay and start retry."""

import hashlib
import tempfile
import unittest
from unittest.mock import patch

from llmtool import lineage_counts, review_repair, start_failure, task_submission_cli
from llmtool.errors import LLMToolError
import review_trust_fixture
import worker_policy_fixture
from test_review_repair import EC2_FAMILY, EXECUTOR, HEAD, PR, TASK, TempTaskStore, _receipt, _record
from test_start_failure import failed_developer


GUIDANCE = 'Check the empty input case.\nKeep the existing output format.'


def setUpModule():
    # Worker policy evaluation also needs a trusted repository on clean runners.
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


class TestRepairGuidance4375(unittest.TestCase):
    def setUp(self):
        worker_policy_fixture.install(self)
        self.calls = []

    def new_store(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return TempTaskStore(temp.name, dict(_record(), pm_session_id='pm-session-1'))

    def dispatch(self, store, guidance=None):
        def record(**request):
            return store.put({'task_id': request['repair_task_id']})

        def adapter(**request):
            self.calls.append(request)
            return {'status': 'DISPATCHED', 'head': HEAD}

        return review_repair.repair_review(
            store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
            remote_test_receipt=_receipt(), current_head=lambda *_: HEAD,
            repair_task_recorder=record, dispatch_adapter=adapter, pm_guidance=guidance)

    def test_replay_and_start_retry_recover_the_dispatched_guidance(self):
        store = self.new_store()
        self.dispatch(store, GUIDANCE)
        packet = self.calls[0]['packet']
        self.assertEqual(packet['pm_guidance'], GUIDANCE)
        root = store.get(TASK)
        claim, = root['review_repair_claims']
        self.assertEqual(claim['pm_guidance']['sha256'],
                         hashlib.sha256(packet['pm_guidance'].encode('utf-8')).hexdigest())

        # Replay a recorded claim before Developer assignment, without retyping guidance.
        repair = store.get(claim['repair_task_id'])
        repair['repair_packet'] = start_failure.canonical(packet)
        store.put(repair)
        store.put(dict(root, review_repair_claims=[dict(claim, state='CLAIMED')]))
        replay = self.dispatch(store)
        self.assertTrue(replay['replayed'])
        self.assertEqual(replay['repair_task_id'], repair['task_id'])
        self.assertEqual(self.calls[1]['packet'], packet)

        # Exercise the packet lookup and binding used by retry-start on the failed D6.
        repair['developer'] = failed_developer(
            provider_profile='agy', provider_type='agy-cli', model='gemini-test',
            source_sha=HEAD, executor_task_id=EXECUTOR, error_code='AGY_CONFIG_INVALID')
        repair['completion'] = {
            'state': 'WAITING_EXECUTOR', 'executor_task_id': EXECUTOR,
            'evidence': {'source_sha': HEAD, 'result_head': None},
        }
        store.put(repair)
        self.assertTrue(start_failure.agy_record_checks(repair).start_failure)
        self.assertEqual(task_submission_cli._start_retry_repair_packet(store, repair), packet)

    def test_guidance_preserves_base_packet_scope_counts_and_limit(self):
        plain = self.new_store()
        guided = self.new_store()
        original = guided.get(TASK)['developer']
        first = self.dispatch(plain)['claim']
        second = self.dispatch(guided, GUIDANCE)['claim']
        base, with_note = self.calls
        self.assertNotIn('pm_guidance', first)
        self.assertNotIn('pm_guidance', base['packet'])
        self.assertEqual(with_note['packet'], dict(base['packet'], pm_guidance=GUIDANCE))
        self.assertEqual(first['packet_sha256'], second['packet_sha256'])
        for field in ('read_paths', 'write_paths'):
            self.assertEqual(with_note['developer'][field], original[field])
        for store, claim in ((plain, first), (guided, second)):
            self.assertEqual((claim['family'], claim['attempt']), (EC2_FAMILY, 1))
            counts = lineage_counts.lineage_counts(store, store.get(TASK), base_family=f'pr-{PR}')
            self.assertEqual((counts['test_fails'], counts['review_repairs']), (1, 0))

        # Exhaust the configured allowance with prior failed attempts.
        limit = review_repair._policy()['test_fail_max']
        prior = [dict(second, attempt=i, state='FAILED', repair_task_id=f'{i:032x}')
                 for i in range(1, limit + 1)]
        guided.put(dict(guided.get(TASK), review_repair_claims=prior))
        with self.assertRaises(LLMToolError) as caught:
            self.dispatch(guided, GUIDANCE)
        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_LIMIT_REACHED')
        self.assertEqual(len(self.calls), 2)

    def test_invalid_guidance_precedes_task_and_claim_writes(self):
        store = self.new_store()
        with patch.object(store, 'put', wraps=store.put) as write_task, \
             patch.object(store, 'compare_and_update', wraps=store.compare_and_update) as write_claim, \
             self.assertRaises(LLMToolError) as caught:
            self.dispatch(store, ' ' * 3)
        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_GUIDANCE_EMPTY')
        write_task.assert_not_called()
        write_claim.assert_not_called()
        self.assertEqual(self.calls, [])
