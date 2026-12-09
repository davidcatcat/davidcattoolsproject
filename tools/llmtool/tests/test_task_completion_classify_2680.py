"""#2680: the two task_completion_part1 readers classify through review_classify.

``_newer_claim_pending`` takes each claim's version from
``review_classify.classify_item_version`` and the status-line word from
``review_classify.classify_verdict_word``. ``is_formal_claude_pass`` takes the
marker and status-line words from ``review_classify.classify_verdict_word``.

Recognised claims (kind formal, security or ruling with a version the
classifier returns) behave as before. A claim the classifier answers unknown
for is skipped by itself; the old result is named in each test.

No credential-shaped string is used: heads and digests are repeated hex
letters.
"""

import unittest
from unittest import mock

from llmtool import review_classify
from llmtool import task_completion
from llmtool import task_completion_part1

HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40
PR = 17
BODY = ('marker\nVerdict: PASS | Version: v1 | HEAD: ' + HEAD +
        '\nFORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n')
DONE = {'pr': PR, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED'}


def _claim(**fields):
    claim = {'pr': PR, 'head_sha': HEAD, 'state': 'DISPATCHED'}
    claim.update(fields)
    return claim


def _ruling(version, **fields):
    claim = _claim(
        purpose='dispute_ruling', reviewer='claude-reviewer', version=version,
        dispute={'pr': PR, 'finding_id': 'F1', 'head_sha': HEAD,
                 'review_version': 1, 'dispute_text_sha256': 'c' * 64})
    claim.update(fields)
    return claim


def _pending(*claims, body=BODY):
    return task_completion._newer_claim_pending(
        {'review_dispatch_claim': [DONE, *claims]}, PR, HEAD, body)


# Claims review_classify answers unknown for. Before #2680 each of these, as a
# newer open claim, blocked the older PASS (old result True); now it is
# skipped (new result False).
UNKNOWN_CLAIMS = {
    'no review_kind, version 91': _claim(version=91),
    'no review_kind, version 500': _claim(version=500),
    'review_kind not formal or security': _claim(review_kind='other', version=2),
    'purpose with a broken ruling shape': _claim(purpose='dispute_ruling', version=2),
    'purpose with another value': _claim(purpose='something_else', version=2),
    'purpose together with review_kind': _ruling(2, review_kind='formal'),
    'formal kind, version above 9999': _claim(review_kind='formal', version=10000),
    'security kind, version above 9999': _claim(review_kind='security', version=10000),
}


class NewerClaimPendingRecognisedTests(unittest.TestCase):
    """Recognised claims behave as before #2680."""

    def test_recognised_newer_open_claims_block(self):
        recognised = {
            'formal, no review_kind': _claim(version=2),
            'formal, review_kind': _claim(review_kind='formal', version=2),
            'ruling': _ruling(2),
        }
        for name, claim in recognised.items():
            self.assertNotEqual(review_classify.classify_item_version(claim),
                                review_classify.UNKNOWN, name)
            for state in ('CLAIMED', 'DISPATCHED', 'UNKNOWN'):
                with self.subTest(claim=name, state=state):
                    self.assertTrue(_pending(dict(claim, state=state)))
            with self.subTest(claim=name, state='COMPLETED'):
                self.assertFalse(_pending(dict(claim, state='COMPLETED')))

    def test_a_security_claim_blocks_until_it_ends_unknown(self):
        # #3940: CLAIMED and DISPATCHED still block; UNKNOWN is a lost attempt
        # and no longer blocks, while COMPLETED never did.
        security = _claim(review_kind='security', version=91)
        for state in ('CLAIMED', 'DISPATCHED'):
            with self.subTest(state=state):
                self.assertTrue(_pending(dict(security, state=state)))
        for state in ('UNKNOWN', 'COMPLETED'):
            with self.subTest(state=state):
                self.assertFalse(_pending(dict(security, state=state)))

    def test_recognised_claim_that_is_not_newer_does_not_block(self):
        self.assertFalse(_pending(_claim(version=1)))
        self.assertFalse(_pending(_ruling(1)))

    def test_recognised_claim_at_another_pr_or_head_does_not_block(self):
        self.assertFalse(_pending(_claim(version=2, pr=PR + 1)))
        self.assertFalse(_pending(_claim(version=2, head_sha=OTHER_HEAD)))

    def test_only_a_pass_status_line_is_read(self):
        for word in ('FIX', 'FAIL', 'BLOCKED', 'pass', 'PASSED'):
            with self.subTest(word=word):
                body = BODY.replace('Verdict: PASS', 'Verdict: ' + word)
                self.assertFalse(_pending(_claim(version=2), body=body))

    def test_a_pass_line_after_another_status_line_is_still_found(self):
        body = ('marker\nVerdict: FAIL | Version: v5 | HEAD: ' + HEAD +
                '\nVerdict: PASS | Version: v1 | HEAD: ' + HEAD + '\n')
        self.assertTrue(_pending(_claim(version=2), body=body))


class NewerClaimPendingUnknownTests(unittest.TestCase):
    """A claim review_classify answers unknown for is skipped by itself."""

    def test_classifier_answers_unknown_for_each_case(self):
        for name, claim in UNKNOWN_CLAIMS.items():
            with self.subTest(claim=name):
                self.assertEqual(review_classify.classify_item_version(claim),
                                 review_classify.UNKNOWN)

    def test_unknown_newer_open_claim_alone_no_longer_blocks(self):
        # Old result: True (any int version above the PASS version blocked).
        # New result: False (the claim is skipped).
        for name, claim in UNKNOWN_CLAIMS.items():
            for state in ('CLAIMED', 'DISPATCHED', 'UNKNOWN'):
                with self.subTest(claim=name, state=state):
                    self.assertFalse(_pending(dict(claim, state=state)))

    def test_unknown_claim_does_not_change_the_result_of_recognised_claims(self):
        for name, claim in UNKNOWN_CLAIMS.items():
            with self.subTest(claim=name, beside='newer recognised'):
                self.assertTrue(_pending(claim, _claim(version=2)))
                self.assertTrue(_pending(_claim(version=2), claim))
            with self.subTest(claim=name, beside='older recognised'):
                self.assertFalse(_pending(claim, _claim(version=1)))

    def test_version_comes_from_review_classify(self):
        newer = _claim(version=2)
        self.assertTrue(_pending(newer))
        with mock.patch.object(task_completion_part1._rc, 'classify_item_version',
                               return_value=review_classify.UNKNOWN) as classify:
            self.assertFalse(_pending(newer))
        self.assertTrue(classify.called)

    def test_status_word_comes_from_review_classify(self):
        newer = _claim(version=2)
        with mock.patch.object(task_completion_part1._rc, 'classify_verdict_word',
                               return_value=review_classify.UNKNOWN) as classify:
            self.assertFalse(_pending(newer))
        classify.assert_called_with('PASS', review_classify.PLACE_STATUS_LINE_COMPLETION)


BINDING = 'binding line for the test'
MARKER = '<!-- activity: type=review_verdict actor={actor} target=PM status={word} -->'
STATUS = 'Verdict: {word} | Version: v1 | HEAD: ' + HEAD


def _claude_body(actor='Claude', marker_word='PASS', status_word='PASS'):
    return '\n'.join((MARKER.format(actor=actor, word=marker_word),
                      STATUS.format(word=status_word),
                      'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT', BINDING))


def _formal_pass(body):
    with mock.patch.object(task_completion, '_review_binding_line',
                           return_value=BINDING):
        return task_completion.is_formal_claude_pass(
            body, task_id='task', run_id='run', contract_digest='digest',
            result_sha=HEAD)


class FormalClaudePassTests(unittest.TestCase):
    def test_recognised_words_behave_as_before(self):
        self.assertTrue(_formal_pass(_claude_body()))
        for marker_word, status_word in (('FIX', 'PASS'), ('FAIL', 'PASS'),
                                         ('PASS', 'FIX'), ('PASS', 'FAIL'),
                                         ('FIX', 'FAIL')):
            with self.subTest(marker=marker_word, status=status_word):
                self.assertFalse(_formal_pass(_claude_body(
                    marker_word=marker_word, status_word=status_word)))

    def test_other_actor_or_head_is_not_a_claude_pass(self):
        self.assertFalse(_formal_pass(_claude_body(actor='Codex')))
        self.assertFalse(_formal_pass(_claude_body().replace(HEAD, OTHER_HEAD)))

    def test_words_outside_the_marker_and_status_patterns_never_pass(self):
        for word in ('BLOCKED', 'pass', 'RULING'):
            with self.subTest(word=word):
                self.assertFalse(_formal_pass(_claude_body(marker_word=word)))
                self.assertFalse(_formal_pass(_claude_body(status_word=word)))

    def test_words_come_from_review_classify(self):
        calls = []

        def classify(word, place):
            calls.append((word, place))
            return review_classify.UNKNOWN

        with mock.patch.object(task_completion_part1._rc, 'classify_verdict_word',
                               side_effect=classify):
            self.assertFalse(_formal_pass(_claude_body()))
        self.assertIn(('PASS', review_classify.PLACE_MARKER_STATUS), calls)

    def test_status_word_is_classified_at_the_completion_place(self):
        calls = []
        real = review_classify.classify_verdict_word

        def classify(word, place):
            calls.append((word, place))
            return real(word, place)

        with mock.patch.object(task_completion_part1._rc, 'classify_verdict_word',
                               side_effect=classify):
            self.assertTrue(_formal_pass(_claude_body()))
        self.assertEqual(calls, [('PASS', review_classify.PLACE_MARKER_STATUS),
                                 ('PASS', review_classify.PLACE_STATUS_LINE_COMPLETION)])


if __name__ == '__main__':
    unittest.main()
