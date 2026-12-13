"""A remote collection refusal before apply leaves a retryable repair."""
import unittest
from unittest.mock import patch

from llmtool import review_repair, task_advance
import test_claude_quota_partial_retry_3828 as fixture


setUpModule = fixture.setUpModule
tearDownModule = fixture.tearDownModule
base = fixture.base


def refused(task_id=fixture.REPAIR_TASK, head=fixture.HEAD):
    return {
        'task_id': task_id, 'state': 'PM_RESPONDED',
        'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_EXECUTOR',
                       'evidence': {'result_head': None}},
        'developer': {
            'provider_profile': 'claude', 'source_sha': head, 'state': 'BLOCKED',
            'error_code': 'REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS',
            'artifact': None, 'artifact_sha256': None,
            'execution': {'status': 'BLOCKED', 'cleanup_status': 'CONFIRMED',
                          'process_exit_code': 0}},
    }


class CollectionTests(unittest.TestCase):
    _advance = fixture.AdvanceTests._advance

    def test_advance_retries_clean_refusal(self):
        clean = fixture.advance_fixture.d6()
        record = refused()
        self.assertEqual(task_advance.derive_repair_state(record, d6=clean), 'BLOCKED')
        result, calls, _ = self._advance(record, clean)
        self.assertEqual(result['step'], 'REPAIR_RETRY')
        self.assertEqual([call['retry_claim_id'] for call in calls], [fixture.REPAIR_TASK])

    def test_incomplete_evidence_keeps_unknown_and_denies_retry(self):
        clean = fixture.advance_fixture.d6()
        for case in ('dirty', 'moved', 'cleanup', 'result'):
            with self.subTest(case=case):
                record = refused()
                snapshot = dict(clean)
                if case == 'dirty':
                    snapshot['dirty'] = True
                elif case == 'moved':
                    snapshot['result_head'] = 'b' * 40
                elif case == 'cleanup':
                    record['developer']['execution']['cleanup_status'] = 'UNKNOWN'
                else:
                    record['developer']['artifact'] = 'recorded change'
                with patch.object(task_advance, '_d6_snapshot', return_value=snapshot):
                    self.assertEqual(task_advance.derive_repair_state(record), 'UNKNOWN')
                    self.assertFalse(review_repair._repair_retry_admitted(
                        fixture._retry_store(record), {'repair_task_id': fixture.REPAIR_TASK}))


class ManualRetryTests(unittest.TestCase):
    setUp = fixture.ManualRetryTests.setUp
    tearDown = fixture.ManualRetryTests.tearDown
    dispatch = fixture.ManualRetryTests.dispatch
    _confirm_rca = fixture.ManualRetryTests._confirm_rca

    def test_new_guidance_starts_a_counted_retry_of_same_verdict(self):
        record = self.store.get(base.TASK)
        record['developer'].update(provider_profile='claude',
                                   backend_session_semantics='CLI_REPORTED_SESSION_ID')
        record.setdefault('pm_session_id', 'pm-session')
        self.store = base.TempTaskStore(self.temp.name, [record])
        self.dispatch(pm_guidance='Fix the reported finding.')
        record = self.store.get(base.TASK)
        first, = record['review_repair_claims']
        repair = refused(first['repair_task_id'], first['head_sha'])
        self.store = base.TempTaskStore(self.temp.name, [record, repair])
        self._confirm_rca()
        self.store = base.TempTaskStore(self.temp.name, [self.store.get(base.TASK), repair])
        snapshot = fixture.ManualRetryTests._snapshot(first, clean=True)
        with patch.object(task_advance, '_d6_snapshot', return_value=snapshot):
            self.dispatch(pm_guidance='Keep the fix inside the allowed files.')
        old, new = self.store.get(base.TASK)['review_repair_claims']
        self.assertEqual((old['state'], new['state'], new['attempt']),
                         ('FAILED', 'DISPATCHED', 2))
        self.assertNotEqual(old['repair_task_id'], new['repair_task_id'])
        self.assertNotEqual(old['pm_guidance']['sha256'], new['pm_guidance']['sha256'])
