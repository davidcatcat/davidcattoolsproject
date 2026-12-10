"""#3940: a merged Task closes on its general (formal) review, never a security claim."""
import unittest

from llmtool import task_advance

HEAD = 'a' * 40
MERGE = 'b' * 40


def _claim(version, state='COMPLETED', kind=None):
    claim = {'pr': 17, 'head_sha': HEAD, 'version': version, 'state': state}
    if kind is not None:
        claim['review_kind'] = kind
    return claim


def _event(version, outcome):
    return {'source': 'REVIEWER', 'source_sha': HEAD, 'version': version,
            'outcome': outcome}


def _target(claims, events):
    record = {'task_id': '1' * 32, 'completion': {
        'state': 'PM_EVIDENCE_READY', 'evidence': {
            'result': {'result_head': HEAD}, 'review_pr_ci': {'stage': 'READY'}}}}
    pr = {'number': 17, 'merged': True, 'head': {'sha': HEAD},
          'merge_commit_sha': MERGE}
    return task_advance._merged_review_target(
        record, claims, events, pr, None, lambda _path: None)


class MergedTargetReviewKindTests(unittest.TestCase):
    def test_unfinished_security_claim_does_not_keep_a_general_pass_open(self):
        claims = [_claim(1), _claim(91, state='DISPATCHED', kind='security')]
        self.assertEqual(_target(claims, [_event(1, 'REVIEW_PASS')]), (17, MERGE))

    def test_security_pass_never_stands_in_for_a_failed_general_review(self):
        claims = [_claim(1), _claim(91, kind='security')]
        events = [_event(1, 'REVIEW_FAIL'), _event(91, 'REVIEW_PASS')]
        self.assertIsNone(_target(claims, events))

    def test_security_pass_never_stands_in_for_an_unfinished_general_review(self):
        claims = [_claim(1, state='DISPATCHED'), _claim(91, kind='security')]
        self.assertIsNone(_target(claims, [_event(91, 'REVIEW_PASS')]))


if __name__ == '__main__':
    unittest.main()
