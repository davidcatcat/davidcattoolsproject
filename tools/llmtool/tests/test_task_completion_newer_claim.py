"""#1132 item 1: a newer open review claim at the same PR and head blocks an older PASS."""
import unittest

from llmtool import task_completion

HEAD = 'a' * 40
BODY = 'marker\nVerdict: PASS | Version: v1 | HEAD: ' + HEAD + '\nFORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n'


def _record(*claims):
    return {'review_dispatch_claim': [dict(pr=17, head_sha=HEAD, **c) for c in claims]}


class NewerClaimPendingTests(unittest.TestCase):
    def test_only_a_newer_open_claim_at_the_same_pr_and_head_blocks(self):
        pending = task_completion._newer_claim_pending
        done = {'version': 1, 'state': 'COMPLETED'}
        for state in ('CLAIMED', 'DISPATCHED', 'UNKNOWN'):
            with self.subTest(state=state):
                self.assertTrue(pending(_record(done, {'version': 2, 'state': state}),
                                        17, HEAD, BODY))
        self.assertFalse(pending(_record(done, {'version': 2, 'state': 'COMPLETED'}), 17, HEAD, BODY))
        self.assertFalse(pending(_record({'version': 1, 'state': 'DISPATCHED'}), 17, HEAD, BODY))
        self.assertFalse(pending(_record(done, {'version': 2, 'state': 'DISPATCHED'}), 18, HEAD, BODY))
        self.assertFalse(pending(_record(done, {'version': 2, 'state': 'DISPATCHED'}), 17, 'b' * 40, BODY))
        self.assertFalse(pending(None, 17, HEAD, BODY))
        self.assertFalse(pending(_record(done), 17, HEAD, 'no verdict line'))

    def test_unknown_security_claim_does_not_block_a_general_pass(self):
        # Security v93 ended UNKNOWN at the same head as a general PASS (v1)
        # and a completed security PASS (v92). Completion must not report a
        # newer claim.
        done = {'version': 1, 'state': 'COMPLETED'}
        security_pass = {'version': 92, 'review_kind': 'security', 'state': 'COMPLETED',
                         'review_result': {'verdict': 'PASS'}}
        lost = {'version': 93, 'review_kind': 'security', 'state': 'UNKNOWN'}
        self.assertFalse(task_completion._newer_claim_pending(
            _record(done, security_pass, lost), 17, HEAD, BODY))

    def test_open_or_unknown_general_claim_still_blocks(self):
        done = {'version': 1, 'state': 'COMPLETED'}
        for state in ('CLAIMED', 'DISPATCHED', 'UNKNOWN'):
            with self.subTest(state=state):
                self.assertTrue(task_completion._newer_claim_pending(
                    _record(done, {'version': 2, 'state': state}), 17, HEAD, BODY))

    def test_open_security_claim_still_blocks_a_general_pass(self):
        done = {'version': 1, 'state': 'COMPLETED'}
        for state in ('CLAIMED', 'DISPATCHED'):
            with self.subTest(state=state):
                claim = {'version': 92, 'review_kind': 'security', 'state': state}
                self.assertTrue(task_completion._newer_claim_pending(
                    _record(done, claim), 17, HEAD, BODY))

    def test_status_line_is_found_across_every_accepted_line_separator(self):
        done = {'version': 1, 'state': 'COMPLETED'}
        for sep in ('\n', '\r\n', '\r', '\u2028', '\u2029', '\x85'):
            body = BODY.replace('\n', sep)
            for state in ('CLAIMED', 'DISPATCHED', 'UNKNOWN'):
                with self.subTest(sep=repr(sep), state=state):
                    self.assertTrue(task_completion._newer_claim_pending(
                        _record(done, {'version': 2, 'state': state}), 17, HEAD, body))


if __name__ == '__main__':
    unittest.main()
