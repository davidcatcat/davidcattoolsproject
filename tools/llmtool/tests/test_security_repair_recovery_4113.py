"""Recover an UNKNOWN security review repair claim whose repair Task never reached a Developer.

The claim is on a security FAIL (security review version 91, one finding); the
repair Task is recorded by review_repair._record_repair_task exactly as the
runtime records it, and is left PM_RESPONDED with no Developer. The recovery
runs with the real D6 process reader (process_status=None); only the registered
D6 Git read is injected, as in the #2418 and #2492 tests.
"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

from test_recover_ec2_claim_2475 import (EXECUTOR, HEAD, PM_SESSION, PR, _arm_root,
                                         _clean_d6, _make_root, _record_pm)
from test_recover_unavailable_neighbour_2418 import _neighbour_on_d6
from llmtool import (codex_direct_developer, review_repair, review_repair_recovery as rec,
                     task_submission_cli)
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id

COMMENT_ID, SECURITY_VERSION = 7012264131, 91
ABANDONMENT = {'reason': 'superseded by a later Task', 'abandoned_at': '2026-12-01T10:00:00Z',
               'pm_session_id': PM_SESSION}


def _security_packet(task_id):
    return {'task': task_id, 'pr': PR, 'executor_task': EXECUTOR, 'failed_head': HEAD,
            'version': SECURITY_VERSION, 'verdict_comment_id': COMMENT_ID,
            'findings_count': 1,
            'reviewer_text_excerpt_untrusted_data': 'F1 missing bounds check'}


def _abandoned_neighbour(execution=None):
    """A Task on the same D6 the PM abandoned while its Developer outcome was unknown."""
    return {'task_id': 'x', 'abandonment': dict(ABANDONMENT), 'developer': {
        'state': 'DEVELOPER_OUTCOME_UNKNOWN', 'executor_task_id': EXECUTOR,
        'execution': execution}}


class SecurityRepairRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')
        self.task_id = _make_root(self.store)
        _arm_root(self.store, self.task_id)
        root = self.store.get(self.task_id)
        self.repair = new_id()
        review_repair._record_repair_task(
            task=root, developer=root['developer'], packet=_security_packet(self.task_id),
            attempt=1, store=self.store, repair_task_id=self.repair, record_pm=_record_pm)
        claim = {'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
                 'version': SECURITY_VERSION, 'attempt': 1, 'family': f'pr-{PR}',
                 'state': 'CLAIMED', 'comment_id': COMMENT_ID, 'repair_task_id': self.repair,
                 'packet_sha256': 'c' * 64, 'claimed_at': '2026-12-01T09:00:00Z'}
        self._cas(review_repair_claims=[claim])
        # The provider launch never happened: the claim was left UNKNOWN.
        self._cas(review_repair_claims=[dict(claim, state='UNKNOWN')])

    def _cas(self, **changes):
        sha = self.store.get(self.task_id)['record_sha256']
        self.store.compare_and_update(self.task_id, expected={'record_sha256': sha}, **changes)

    def _claim(self):
        return next(item for item in self.store.get(self.task_id)['review_repair_claims']
                    if item['repair_task_id'] == self.repair)

    def _recover(self):
        return rec.recover_unknown_claim(
            store=self.store, task_id=self.task_id, executor_task=EXECUTOR, pr_number=PR,
            repair_task_id=self.repair, registered_d6=_clean_d6(HEAD), process_status=None)

    def _refused(self):
        with self.assertRaises(LLMToolError) as caught:
            self._recover()
        self.assertEqual(caught.exception.review_repair_code,
                         'REPAIR_RECOVERY_EVIDENCE_INVALID')
        self.assertEqual(self._claim()['state'], 'UNKNOWN')

    def test_security_claim_recovers_from_stored_records(self):
        # The stored item is the security wording review_repair wrote.
        last = self.store.get(self.repair)['pm_assignment']['acceptance'][-1]
        self.assertTrue(last.startswith(
            f'Repair attempt 1/{review_repair.MAX_REPAIR_ATTEMPTS} for security verdict '
            f'comment id {COMMENT_ID}, failed HEAD {HEAD}, security review version '
            f'{SECURITY_VERSION}, findings count 1.'))
        before = self.store.get(self.task_id)
        result = self._recover()
        self.assertTrue(result['recovered'])
        self.assertEqual(result['claim']['state'], 'CLAIMED')
        self.assertEqual(self.store.get(self.task_id)['review_repair_claims'],
                         [dict(item, state='CLAIMED')
                          for item in before['review_repair_claims']])
        self.assertIsNone(self.store.get(self.repair).get('developer'))

    def test_recover_claim_command_restores_the_security_claim(self):
        # The command adapter `task repair --recover-claim` uses, with the real PM
        # caller check and the real D6 process reader; only the registered D6 Git
        # read is replaced, as in the #2418 and #2492 tests.
        before = self.store.get(self.task_id)
        args = Namespace(
            task_id=self.task_id, executor_task=EXECUTOR, pr=PR, recover_claim=self.repair,
            pm_session=PM_SESSION, from_hosted_linux=False, auto_review=False, family=None,
            high_debug_task=None, high_debug_ref=None, high_debug_family=None, guidance=None)
        out = io.StringIO()
        with mock.patch.object(review_repair, '_registered_d6', _clean_d6(HEAD)), \
                contextlib.redirect_stdout(out):
            task_submission_cli.run_task_repair(args, store=self.store)
        answer = json.loads(out.getvalue())
        self.assertTrue(answer['recovered'])
        self.assertEqual(answer['claim']['state'], 'CLAIMED')
        self.assertEqual(answer['claim']['repair_task_id'], self.repair)
        self.assertEqual(self.store.get(self.task_id)['review_repair_claims'],
                         [dict(item, state='CLAIMED')
                          for item in before['review_repair_claims']])
        self.assertIsNone(self.store.get(self.repair).get('developer'))

    def test_abandoned_neighbour_without_a_recorded_process_does_not_block(self):
        with _neighbour_on_d6(self.store, _abandoned_neighbour()):
            self.assertEqual(rec._d6_process_status(self.store, EXECUTOR), 'NONE')
            result = self._recover()
        self.assertTrue(result['recovered'])
        self.assertEqual(self._claim()['state'], 'CLAIMED')

    def test_abandoned_neighbour_with_a_live_process_refuses(self):
        pid = os.getpid()
        live = {'child_pid': pid,
                'child_start_time': codex_direct_developer.process_start_time(pid),
                'child_pgid': os.getpgid(pid)}
        with _neighbour_on_d6(self.store, _abandoned_neighbour(live)):
            self.assertEqual(rec._d6_process_status(self.store, EXECUTOR), 'ALIVE')
            self._refused()

    def test_any_other_security_item_refuses(self):
        good = self.store.get(self.repair)
        last = good['pm_assignment']['acceptance'][-1]
        total = review_repair.MAX_REPAIR_ATTEMPTS
        formal = last.replace('security ', '')
        cases = {
            'attempt': last.replace(f'attempt 1/{total} ', f'attempt 2/{total} '),
            'total': last.replace(f'attempt 1/{total} ', 'attempt 1/99 '),
            'comment id': last.replace(str(COMMENT_ID), str(COMMENT_ID + 1)),
            'head': last.replace(HEAD, 'f' * 40),
            'version': last.replace(f'version {SECURITY_VERSION},',
                                    f'version {SECURITY_VERSION + 1},'),
            'formal wording': formal,
            'second security word only': last.replace('security ', '', 1),
            'first security word only': formal.replace(
                'for verdict', 'for security verdict', 1),
            'tail': last.replace('untrusted reference data.', 'reference data.'),
        }
        root, claim = self.store.get(self.task_id), self._claim()
        rec.check_identity(root, good, claim)   # the stored item itself passes
        for label, item in cases.items():
            with self.subTest(label):
                self.assertNotEqual(item, last)
                assignment = dict(good['pm_assignment'],
                                  acceptance=good['pm_assignment']['acceptance'][:-1] + [item])
                response = json.loads(good['response'])
                response['developer_assignment']['acceptance'][-1] = item
                repair = dict(good, pm_assignment=assignment, response=json.dumps(response))
                with self.assertRaises(LLMToolError) as caught:
                    rec.check_identity(root, repair, claim)
                self.assertEqual(caught.exception.review_repair_code,
                                 'REPAIR_RECOVERY_EVIDENCE_INVALID')


if __name__ == '__main__':
    unittest.main()
