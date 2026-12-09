"""#3891: a withheld security review does not block a later security PASS.

A security review whose text was withheld (#981) is stored as a COMPLETED
security claim with review_result verdict BLOCKED and empty review_text. The
merge security gate must skip that claim but still require a real security
PASS at the exact head.

The claims here are synthetic shapes with verdict words and a repeated
hexadecimal head only; no credential-shaped value is used.
"""

import unittest

from llmtool import review_classify, task_advance


HEAD = 'a' * 40
NUMBER = 17
NOT_PASS = 'MERGE_SECURITY_REVIEW_NOT_PASS'


def _security_claim(verdict, *, head=HEAD, version=91, state='COMPLETED',
                    text='', include_text=True):
    result = {'verdict': verdict, 'head': head}
    if include_text:
        result['review_text'] = text
    return {
        'pr': NUMBER,
        'head_sha': head,
        'version': version,
        'review_kind': 'security',
        'state': state,
        'review_result': result,
    }


def _withheld(version=95, head=HEAD):
    return _security_claim('BLOCKED', head=head, version=version, text='')


def _github_get(path):
    if path == f'issues/{NUMBER}/comments?per_page=100':
        return []
    raise AssertionError(f'unexpected read: {path}')


def _gate(claims):
    return task_advance._merge_security_claim(
        {'review_dispatch_claim': claims}, NUMBER, HEAD, [], github_get=_github_get)


class WithheldReviewClassifyTests(unittest.TestCase):
    def test_a_withheld_security_claim_is_true(self):
        self.assertIs(
            review_classify.is_withheld_security_review(_withheld()), True)

    def test_blocked_with_text_is_false(self):
        self.assertIs(review_classify.is_withheld_security_review(
            _security_claim('BLOCKED', text='a finding')), False)

    def test_blocked_without_the_text_key_is_not_empty_text(self):
        self.assertIs(review_classify.is_withheld_security_review(
            _security_claim('BLOCKED', include_text=False)), False)

    def test_a_non_completed_security_claim_is_false(self):
        for state in ('CLAIMED', 'DISPATCHED', 'UNKNOWN'):
            with self.subTest(state=state):
                self.assertIs(review_classify.is_withheld_security_review(
                    _security_claim('BLOCKED', state=state, text='')), False)

    def test_a_formal_claim_is_false(self):
        formal = {
            'pr': NUMBER,
            'head_sha': HEAD,
            'version': 2,
            'state': 'COMPLETED',
            'review_result': {
                'verdict': 'BLOCKED', 'head': HEAD, 'review_text': '',
            },
        }
        self.assertIs(
            review_classify.is_withheld_security_review(formal), False)

    def test_other_security_verdicts_are_false(self):
        for verdict in ('PASS', 'FIX', 'FAIL'):
            with self.subTest(verdict=verdict):
                self.assertIs(review_classify.is_withheld_security_review(
                    _security_claim(verdict, text='')), False)


class MergeSecurityGateWithheldTests(unittest.TestCase):
    def test_withheld_then_pass_at_the_same_head_passes(self):
        self.assertIsNone(_gate([
            _withheld(version=95),
            _security_claim('PASS', version=96),
        ]))

    def test_pass_then_withheld_at_the_same_head_passes(self):
        self.assertIsNone(_gate([
            _security_claim('PASS', version=96),
            _withheld(version=95),
        ]))

    def test_withheld_claim_alone_still_refuses(self):
        self.assertEqual(_gate([_withheld()]), NOT_PASS)

    def test_a_real_non_pass_beside_a_pass_and_a_withheld_still_refuses(self):
        for verdict in ('FIX', 'FAIL', 'BLOCKED'):
            text = 'a finding' if verdict == 'BLOCKED' else ''
            with self.subTest(verdict=verdict):
                bad = _security_claim(verdict, version=97, text=text)
                after_pass = [
                    _withheld(version=95),
                    _security_claim('PASS', version=96),
                    bad,
                ]
                before_pass = [
                    bad,
                    _security_claim('PASS', version=96),
                    _withheld(version=95),
                ]
                self.assertEqual(_gate(after_pass), NOT_PASS)
                self.assertEqual(_gate(before_pass), NOT_PASS)


if __name__ == '__main__':
    unittest.main()
