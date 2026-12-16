"""Regression coverage for security rulings, a Mac rerun and uncovered PR paths."""
import unittest
from unittest.mock import patch

from llmtool import task_advance
import test_advance_records_security_fix_3842 as security
import test_task_advance as advance
import test_task_advance_mac_capacity as mac


def setUpModule():
    security.setUpModule()
    advance.setUpModule()


def tearDownModule():
    advance.tearDownModule()
    security.tearDownModule()


class WorkflowTests(unittest.TestCase):
    def test_uncovered_pr_stops_without_dispatch_or_merge(self):
        reply = ({'total_count': 0, 'check_runs': []}, [{'filename': 'src/app.py'}])
        result, dispatched, _, repaired, gh_calls = advance.advance_with_ci_repair(reply)
        self.assertEqual(result['step'], 'STOPPED')
        self.assertIn('NO_REQUIRED_CHECK_CAN_RUN', result['codes'])
        self.assertIn('No required check can run', result['result']['message'])
        self.assertEqual((dispatched, repaired, gh_calls), ([], [], []))

    def test_mac_rerun_waits_only_for_valid_same_head_jobs(self):
        running = dict(mac._make_job('shards (1/2)', None, job_id=301), status='in_progress')
        cases = (
            (mac._make_job('select'), 'WAITING_CI', ['MAC_CI_RERUN_PENDING']),
            (mac._make_job('select', head='b' * 40), 'CI_FAILED', None),
            (mac._make_job('select', None), 'WAITING_CI', [task_advance.MAC_CI_EVIDENCE_UNAVAILABLE]),
        )
        for sibling, expected_step, expected_codes in cases:
            with self.subTest(sibling=sibling):
                get = mac._make_fake_github_get({'total_count': 2, 'jobs': [running, sibling]})
                repairs = []
                step, codes, _ = mac._call_route(mac._make_run(), get, repairs)
                self.assertEqual(step, expected_step)
                if expected_codes is not None:
                    self.assertEqual(codes, expected_codes)
                    self.assertEqual(repairs, [])


class SecurityTests(unittest.TestCase):
    setUp = security.AdvanceRecordsSecurityFixTests.setUp
    _advance = security.AdvanceRecordsSecurityFixTests._advance
    _plan = security.AdvanceRecordsSecurityFixTests._plan

    def test_only_full_withdrawal_and_later_security_pass_clear_the_gate(self):
        verdict_text = security._verdict_text

        def two_findings(**kwargs):
            lines = verdict_text(**kwargs).splitlines()
            return '\n'.join(
                [line for line in lines if not line.strip().startswith('Finding')] +
                ['Finding: F1 [High] module.py:1 First issue.',
                 'Finding: F2 [Medium] module.py:2 Second issue.'])

        with patch.object(security, '_verdict_text', two_findings):
            security._seed(self.real)
        security._manual_review_result(self.real)
        record = self.real.get(security.TASK)
        fail, = record['review_dispatch_claim']
        result = fail['review_result']
        ruling = {'state': 'RULED', 'pr': security.PR, 'head_sha': security.HEAD,
                  'review_version': 91, 'ruling': {'outcome': 'WITHDRAWN',
                  'head_sha': security.HEAD, 'review_version': 91}}
        record['review_disputes'] = [dict(ruling, finding_id='F1')]
        with patch.object(self.store, 'get', return_value=record):
            partial = self._advance()
            self.assertEqual(partial['step'], security.NOT_PASS)
            self.assertIn('task repair', partial['next'])
            record['review_disputes'].append(dict(ruling, finding_id='F2'))
            withdrawn = self._advance()
            self.assertEqual(withdrawn['step'], security.NOT_PASS)
            self.assertNotIn('repair_command', withdrawn['result'])
            self.assertIn('task review-dispatch', withdrawn['next'])
            self.assertIn('--version 92', withdrawn['next'])
            text = security._verdict_text(task_id=security.TASK, digest=result['contract_digest'],
                                          verdict='PASS', version=92, kind='security')
            record['review_dispatch_claim'].append(dict(
                fail, version=92, review_result=dict(result, verdict='PASS', review_text=text)))
            self.assertEqual(self._plan()['step'], 'DISPATCH_REVIEW')
            posted = {'id': 1, 'body': result['review_text'], 'created_at': security.STAMP}
            self.assertIsNone(task_advance._merge_security_claim(
                record, security.PR, security.HEAD, record['completion_events'],
                github_get=lambda path: [posted]))
            record['review_disputes'].pop()
            self.assertEqual(self._plan()['step'], security.NOT_PASS)
