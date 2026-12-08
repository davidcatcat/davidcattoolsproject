"""#3806: the merge security gate reads a posted security verdict comment.

PR 3806 (Task 74d31469) stopped REVIEW_SECURITY_UNKNOWN at head 6a9312a1 although
its v92 security verdict comment says PASS. The #3628 flow posts a security
verdict with the security marker (type=security_review_verdict) and the
security binding line; the gate accepted only the formal review_verdict
marker, so every posted security verdict read as malformed.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import task_advance  # noqa: E402

HEAD = 'a' * 40
OTHER = 'b' * 40
UNKNOWN = 'MERGE_SECURITY_REVIEW_UNKNOWN'
NOT_PASS = 'MERGE_SECURITY_REVIEW_NOT_PASS'
STAMP = '2026-12-08T00:00:00Z'


def security_body(status='PASS', *, marker_status=None, head=HEAD, binding_head=None,
                  version=92):
    marker_status = marker_status or status
    binding_head = binding_head or head
    return '\n'.join((
        f'<!-- activity: type=security_review_verdict actor=Codex target=PM '
        f'status={marker_status} -->',
        f'Verdict: {status} | Version: v{version} | HEAD: {head}',
        'SECURITY ACCEPT' if status == 'PASS' else 'SECURITY FINDINGS',
        f'LLMTOOL-SECURITY-REVIEW-BINDING v1 task={"1" * 32} run={"2" * 32} '
        f'contract={"3" * 64} head={binding_head}',
        'Summary text.',
    ))


def comment(body, *, comment_id=7, updated_at=STAMP):
    return {'id': comment_id, 'body': body, 'created_at': STAMP, 'updated_at': updated_at}


def code(*bodies, **kwargs):
    return task_advance._security_comment_code(
        [comment(body, comment_id=index + 1, **kwargs) for index, body in enumerate(bodies)],
        HEAD)


class SecurityMarkerTests(unittest.TestCase):
    def test_posted_security_pass_passes(self):
        self.assertIsNone(code(security_body('PASS')))

    def test_posted_security_fix_or_fail_refuses(self):
        for status in ('FIX', 'FAIL'):
            with self.subTest(status=status):
                self.assertEqual(code(security_body(status)), NOT_PASS)

    def test_marker_and_status_line_that_disagree_fail_closed(self):
        self.assertEqual(code(security_body('PASS', marker_status='FIX')), UNKNOWN)
        self.assertEqual(code(security_body('FIX', marker_status='PASS')), NOT_PASS)

    def test_security_binding_for_another_head_fails_closed(self):
        self.assertEqual(code(security_body('PASS', binding_head=OTHER)), UNKNOWN)

    def test_security_verdict_for_another_head_is_ignored(self):
        self.assertIsNone(code(security_body('FIX', head=OTHER)))

    def test_edited_security_pass_refuses(self):
        self.assertEqual(code(security_body('PASS'), updated_at='2026-12-08T00:01:00Z'),
                         NOT_PASS)

    def test_pass_then_fix_at_the_same_head_refuses(self):
        self.assertEqual(code(security_body('PASS', version=91), security_body('FIX')), NOT_PASS)

    def test_marker_status_helper(self):
        self.assertEqual(task_advance._verdict_marker_status(
            '<!-- activity: type=security_review_verdict actor=Codex target=PM status=PASS -->'),
            'PASS')
        self.assertEqual(task_advance._verdict_marker_status(
            '<!-- activity: type=review_verdict actor=Claude target=PM status=FIX -->'), 'FIX')
        self.assertIsNone(task_advance._verdict_marker_status('<!-- activity: type=other -->'))


if __name__ == '__main__':
    unittest.main()
