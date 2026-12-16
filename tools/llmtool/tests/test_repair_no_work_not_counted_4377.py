"""#4377: only proven no-work attempts leave the test repair budget intact."""
import unittest
from unittest.mock import Mock

from llmtool import lineage_counts, repair_policy


REPAIR = '2' * 32
HEAD = 'a' * 40
ABANDONED = {'reason': 'Cancelled before launch', 'pm_session_id': 'pm-session',
             'abandoned_at': '2026-12-17T00:00:00Z'}


def failed(state='DEVELOPER_UNAVAILABLE', profile='opencode', code='OPENCODE_PROVIDER_FAILED'):
    developer = {'state': state, 'provider_profile': profile, 'error_code': code}
    return {'task_id': REPAIR, 'developer': developer,
            'completion': {'state': 'WAITING_EXECUTOR', 'evidence': {'result_head': None}}}


def waiting(state):
    return {'task_id': REPAIR, 'developer': {'state': state},
            'abandonment': ABANDONED}


def counts(record, *, family='pr-17-ec2', comment_id=None):
    claim = {'family': family, 'pr': 17, 'head_sha': HEAD, 'state': 'FAILED',
             'repair_task_id': REPAIR, 'comment_id': comment_id}
    task = {'task_id': '1' * 32, 'review_repair_claims': [claim]}
    store = Mock()
    if isinstance(record, Exception):
        store.get.side_effect = record
    else:
        store.get.return_value = record
    return lineage_counts.lineage_counts(store, task, base_family='pr-17')


class NoWorkRepairTests(unittest.TestCase):
    def test_route_failure_without_work(self):
        for state in ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_OUTCOME_UNKNOWN'):
            for profile, code in (('opencode', 'OPENCODE_PROVIDER_FAILED'),
                                  ('agy', 'AGY_CONFIG_INVALID'),
                                  ('opencode', 'OPENCODE_RUNTIME_UNAVAILABLE')):
                with self.subTest(state=state, code=code):
                    self.assertEqual(counts(failed(state, profile, code))['test_fails'], 0)

    def test_requires_route_specific_cause_and_exit_diagnostic(self):
        for record in (failed(profile='agy', code='AGY_EXIT_NONZERO'),
                       failed(profile='agy', code='AGY_REQUEST_INVALID'),
                       failed(profile='agy', code='AGY_QUOTA_EXHAUSTED'),
                       failed(profile='opencode', code='OPENCODE_OUTPUT_INVALID'),
                       failed(profile='opencode', code='AGY_ENV_INVALID'),
                       failed(state='DEVELOPER_OUTPUT_REJECTED')):
            with self.subTest(record=record):
                self.assertEqual(counts(record)['test_fails'], 1)

    def test_only_abandoned_pending_or_dispatching(self):
        for state in ('DEVELOPER_PENDING', 'DEVELOPER_DISPATCHING'):
            record = waiting(state)
            self.assertEqual(counts(record)['test_fails'], 0)
            del record['abandonment']
            self.assertEqual(counts(record)['test_fails'], 1)
        self.assertEqual(counts(waiting('DEVELOPER_OUTCOME_UNKNOWN'))['test_fails'], 1)

    def test_any_work_or_malformed_evidence_counts(self):
        for record in (failed(), failed('DEVELOPER_OUTCOME_UNKNOWN'),
                       waiting('DEVELOPER_PENDING'), waiting('DEVELOPER_DISPATCHING')):
            for field, value in (('execution', {}), ('usage', {}), ('artifact', 'patch'),
                                 ('artifact_sha256', 'b' * 64), ('changed_files', ['x.py']),
                                 ('changed_files', ''), ('progress', {}),
                                 ('reported', {'summary': 'Edited file'})):
                with self.subTest(state=record['developer']['state'], field=field):
                    developer = dict(record['developer'], **{field: value})
                    self.assertEqual(counts(dict(record, developer=developer))['test_fails'], 1)
            for evidence in ({'result_head': HEAD}, {'result': {'result_head': HEAD}},
                             {'result': {'result_head': None}}, []):
                with self.subTest(state=record['developer']['state'], evidence=evidence):
                    changed = dict(record, completion={'evidence': evidence})
                    self.assertEqual(counts(changed)['test_fails'], 1)

    def test_unreadable_missing_or_mismatched_record_counts(self):
        for record in (OSError(), None, {}, dict(failed(), task_id='3' * 32)):
            self.assertEqual(counts(record)['test_fails'], 1)

    def test_existing_exemptions_keep_their_proof_requirements(self):
        blocked = failed('BLOCKED', profile='agy', code='AGY_BLOCKED')
        execution = {'status': 'DONE', 'cleanup_status': 'CONFIRMED'}
        blocked['developer']['execution'] = execution
        self.assertEqual(counts(blocked)['test_fails'], 0)
        execution['cleanup_status'] = 'UNKNOWN'
        self.assertEqual(counts(blocked)['test_fails'], 1)
        for code in ('REMOTE_HOST_BUSY', 'REMOTE_HOST_HELD'):
            busy = failed(profile='claude', code=code)
            self.assertEqual(counts(busy)['test_fails'], 1)
            busy['developer']['error_cause'] = 'REMOTE_D6_UNCHANGED'
            self.assertEqual(counts(busy)['test_fails'], 0)

    def test_review_and_legacy_claims_still_spend_review_budget_and_caps_stay(self):
        for comment in (9, None):
            result = counts(failed(), family='pr-17', comment_id=comment)
            self.assertEqual(result['review_repairs'], 1)
            self.assertEqual(result['review_heads'], {HEAD: 'FAIL'})
            self.assertEqual(result['test_fails'], 0)
        policy = repair_policy.load_policy()
        self.assertEqual((policy['repair_max'], policy['test_fail_max']), (5, 5))
