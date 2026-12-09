"""#3795: once a head has a security claim, the next dispatch is the formal review.

dispatch_review derives the review kind from the version (91 and up is
security). After #3813 let advance reach DISPATCH_REVIEW on a head with a
security PASS, the step took one above every claim version, so it started a
second security review (ffde2fe3: v91 PASS then v92 at the same head; again
v93 then v94) instead of the formal review.
"""

import unittest

from llmtool import task_advance

try:
    from tests.test_review_claim_unknown_next_3253 import (
        HEAD, base_record, run_advance, setUpModule, tearDownModule, unknown_claim)
    from tests.test_task_advance import unusable_claim
except ImportError:
    from test_review_claim_unknown_next_3253 import (  # noqa: F401
        HEAD, base_record, run_advance, setUpModule, tearDownModule, unknown_claim)
    from test_task_advance import unusable_claim

OTHER = 'b' * 40


def security_claim(version=91, verdict='PASS', head=HEAD):
    return {'executor_task': 'executor-1', 'pr': 17, 'head_sha': head, 'version': version,
            'state': 'COMPLETED', 'review_kind': 'security',
            'review_result': {'verdict': verdict, 'head': head}}


class NextVersionRuleTests(unittest.TestCase):
    def test_security_at_head_counts_formal_versions_only(self):
        self.assertEqual(task_advance._next_version([1, 3, 91, 92], True), 4)
        self.assertEqual(task_advance._next_version([91], True), 1)
        self.assertEqual(task_advance._next_version([90, 91], True), 91)

    def test_without_security_at_head_the_rule_is_unchanged(self):
        self.assertEqual(task_advance._next_version([1, 3, 91, 92], False), 93)
        self.assertEqual(task_advance._next_version([], False), 1)

    def test_security_pass_at_head_reader(self):
        record = base_record(review_dispatch_claim=[security_claim(head=OTHER)])
        self.assertFalse(task_advance._security_pass_at_head(record, HEAD))
        self.assertTrue(task_advance._security_pass_at_head(record, OTHER))
        ruling = {'pr': 17, 'head_sha': HEAD, 'version': 92, 'state': 'COMPLETED',
                  'purpose': 'dispute_ruling'}
        self.assertFalse(task_advance._security_pass_at_head(
            base_record(review_dispatch_claim=[ruling]), HEAD))

    def test_unsettled_security_claim_keeps_the_security_range(self):
        # 0ac29ff4 (PR 3819): v92 at the new head stopped UNKNOWN on a quota
        # limit; the head still needs its security review.
        unsettled = dict(security_claim(92), state='UNKNOWN')
        del unsettled['review_result']
        for claim in (unsettled, security_claim(92, verdict='FIX')):
            with self.subTest(state=claim['state']):
                record = base_record(review_dispatch_claim=[
                    security_claim(91, verdict='FIX', head=OTHER), claim])
                self.assertFalse(task_advance._security_pass_at_head(record, HEAD))
                self.assertEqual(task_advance._next_review_version(record, None, HEAD), 93)

    def test_next_review_version_uses_the_head(self):
        record = base_record(review_dispatch_claim=[unknown_claim(1), security_claim(91)])
        self.assertEqual(task_advance._next_review_version(record, None, HEAD), 2)
        self.assertEqual(task_advance._next_review_version(record, None, OTHER), 92)
        self.assertEqual(task_advance._next_review_version(record, None), 92)
        self.assertEqual(task_advance._next_review_version(record, 7, HEAD), 7)


class AdvanceDispatchesTheFormalVersionTests(unittest.TestCase):
    def test_refusal_rerun_after_a_security_pass_is_formal(self):
        record = base_record(review_dispatch_claim=[unusable_claim(), security_claim(91)])
        result, dispatched, _ = run_advance(record)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(dispatched[0]['version'], 2)

    def test_named_next_version_after_a_security_pass_is_formal(self):
        record = base_record(review_dispatch_claim=[unknown_claim(1), security_claim(91)])
        result, dispatched, _ = run_advance(record)
        self.assertEqual(result['next'], 'DISPATCH_REVIEW version=2')
        self.assertEqual(dispatched, [])

    def test_security_claim_on_another_head_keeps_the_old_rule(self):
        record = base_record(review_dispatch_claim=[
            unusable_claim(), security_claim(91, head=OTHER)])
        result, dispatched, _ = run_advance(record)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(dispatched[0]['version'], 92)


if __name__ == '__main__':
    unittest.main()
