"""#3967: dispute commands compare a verdict only with verdicts of the same review kind."""

import unittest
from unittest.mock import patch

from llmtool import task_submission_cli
from llmtool.errors import LLMToolError


TASK = 'a' * 32
HEAD = 'c' * 40
PR = 42
FINDING = 'Finding: F1 [High] tools/a.py:1 missing guard\n'
FORMAL_REVIEWER = 'reviewer-00000000000000000001'
SECURITY_REVIEWER = 'reviewer-00000000000000000002'
REPOSITORY = 'davidcatcat/davidcattoolsproject'
EVIDENCE_REF = f'https://github.com/{REPOSITORY}/pull/{PR}#issuecomment-1001'


def _claim(*, version, verdict, kind='formal', findings=FINDING, reviewer_task=None):
    text = findings if verdict in ('FAIL', 'FIX') else 'Verdict: PASS'
    claim = {
        'pr': PR, 'head_sha': HEAD, 'version': version, 'state': 'COMPLETED',
        'reviewer_task': reviewer_task or (
            SECURITY_REVIEWER if kind == 'security' else FORMAL_REVIEWER),
        'native_session_id': 'review-session-1',
        'review_result': {'verdict': verdict, 'head': HEAD, 'review_text': text},
    }
    if kind == 'security':
        claim['review_kind'] = 'security'
    return claim


def _record(claims, events=None):
    record = {'task_id': TASK, 'review_dispatch_claim': claims, 'review_disputes': []}
    if events is not None:
        record['completion_events'] = events
    return record


def _event(*, version, kind=None):
    event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': version,
             'outcome': 'REVIEW_PASS'}
    if kind is not None:
        event['review_kind'] = kind
    return event


class _RecordStore:
    def __init__(self, record):
        self.record = record

    def get(self, task_id):
        if task_id != TASK:
            raise AssertionError('unexpected task')
        return self.record

    def compare_and_update(self, task_id, *, expected, review_disputes):
        self.record = dict(self.record, review_disputes=review_disputes)
        return self.record


class DisputeReviewKindTests(unittest.TestCase):
    def test_security_pass_does_not_hide_general_fail(self):
        formal = _claim(version=1, verdict='FAIL')
        security = _claim(version=91, verdict='PASS', kind='security')
        record = _record([security, formal], events=[_event(version=91, kind='security')])

        chosen = task_submission_cli._check_newer_formal_outcome(
            record, pr=PR, head_sha=HEAD, review_version=1)
        self.assertIs(chosen, formal)

        claim, findings = task_submission_cli._dispute_fail_verdict(record, PR, HEAD)
        self.assertIs(claim, formal)
        self.assertEqual(findings, {'F1': 'High'})

        store = _RecordStore(_record([security, formal]))
        arbiter = {'reviewer': 'codex-reviewer', 'family': 'codex', 'fresh_session': True}
        with patch.object(task_submission_cli, '_dispute_arguments', return_value=REPOSITORY), \
                patch.object(task_submission_cli, '_dispute_arbiter', return_value=arbiter):
            result = task_submission_cli.dispute_open(
                store, TASK, pr=PR, finding_id='F1', evidence_ref=EVIDENCE_REF,
                current_head=lambda _record, _pr: HEAD)
        self.assertEqual(result['state'], 'OPEN')
        self.assertEqual(result['head_sha'], HEAD)
        self.assertEqual(store.record['review_disputes'][0]['review_version'], 1)

    def test_newer_general_claim_still_refuses(self):
        formal = _claim(version=1, verdict='FAIL')
        newer = _claim(version=2, verdict='PASS')
        cases = (
            ('claim', _record([formal, newer])),
            ('event', _record([formal], events=[_event(version=2)])),
        )
        for form, record in cases:
            with self.subTest(form=form):
                with self.assertRaises(LLMToolError) as caught:
                    task_submission_cli._check_newer_formal_outcome(
                        record, pr=PR, head_sha=HEAD, review_version=1)
                self.assertEqual(caught.exception.dispute_code, 'DISPUTE_VERDICT_NEWER')

    def test_failed_security_review_can_be_disputed(self):
        formal_pass = _claim(version=2, verdict='PASS')
        security_fail = _claim(version=91, verdict='FAIL', kind='security')
        record = _record([formal_pass, security_fail])

        claim, findings = task_submission_cli._dispute_fail_verdict(record, PR, HEAD)
        self.assertIs(claim, security_fail)
        self.assertEqual(findings, {'F1': 'High'})

        chosen = task_submission_cli._check_newer_formal_outcome(
            record, pr=PR, head_sha=HEAD, review_version=91)
        self.assertIs(chosen, security_fail)


if __name__ == '__main__':
    unittest.main()
