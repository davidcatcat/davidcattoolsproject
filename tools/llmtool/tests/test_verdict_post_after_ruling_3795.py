"""#3795: a dispute ruling comment at a head does not block a later formal verdict post."""

from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import review_dispatch  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402

import review_trust_fixture  # noqa: E402


TASK = 'a' * 32
RUN = 'b' * 32
HEAD = 'c' * 40
CONTRACT = 'd' * 64
LOGIN = 'reviewer-user'
PR = 42
CREATED = '2026-12-08T10:00:00Z'
EDITED = '2026-12-08T10:05:00Z'
SECURITY_MARKER = (
    '<!-- activity: type=security_review_verdict actor=Codex target=PM status=FIX -->')


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _binding_line(*, head=HEAD):
    return f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} contract={CONTRACT} head={head}'


def _verdict_text(*, version=1, verdict='PASS', head=HEAD, extra='Review body.'):
    marker_status = 'PASS' if verdict == 'PASS' else 'FIX'
    displayed = 'PASS' if verdict == 'PASS' else 'FAIL'
    lines = [
        f'<!-- activity: type=review_verdict actor=Codex target=PM status={marker_status} -->',
        f'Verdict: {displayed} | Version: v{version} | HEAD: {head}',
        _binding_line(head=head),
    ]
    if verdict == 'PASS':
        lines.append('FORMAL SECURITY/FUNCTIONAL/QA ACCEPT')
    if extra:
        lines.append(extra)
    return '\n'.join(lines)


def _ruling_text(*, finding='F1', outcome='UPHELD', review_version=1, head=HEAD,
                 extra='The finding stands.'):
    lines = [
        f'<!-- activity: type=dispute_ruling actor=Codex target=PM status={outcome} -->',
        f'Ruling: {finding} {outcome} | PR: #{PR} | Version: {review_version} | HEAD: {head}',
        _binding_line(head=head),
    ]
    if extra:
        lines.append(extra)
    return '\n'.join(lines)


class VerdictPostAfterRulingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name).resolve()
        self.store = SimpleNamespace(root=root / 'store')
        self.task = {
            'task_id': TASK,
            'run_id': RUN,
            'task_binding': {
                'task_id': TASK,
                'run_id': RUN,
                'contract_digest': CONTRACT,
            },
        }
        self.post_dir = root / 'posts'
        patcher = patch.object(
            review_dispatch, '_verdict_post_dir',
            lambda _store: review_dispatch._private_post_dir(self.post_dir))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = 1000.0
        self.comments = []
        self.posts = []

    def _claim(self, *, version=3, reviewer_task='reviewer-v3', text=None):
        verdict_text = text if text is not None else _verdict_text(version=version)
        return {
            'executor_task': 'executor-d6',
            'pr': PR,
            'head_sha': HEAD,
            'version': version,
            'state': 'COMPLETED',
            'reviewer_task': reviewer_task,
            'native_session_id': 'codex-thread',
            'account_mode': 'CODEX_CLI',
            'review_result': {
                'task_id': TASK,
                'run_id': RUN,
                'contract_digest': CONTRACT,
                'head': HEAD,
                'verdict': 'PASS',
                'review_text': verdict_text,
            },
        }

    def _comment(self, comment_id, body, login=LOGIN, created=CREATED, updated=CREATED):
        return {'id': comment_id, 'user': {'login': login}, 'body': body,
                'created_at': created, 'updated_at': updated}

    def _poster(self, _root, pr_number, body):
        self.posts.append((pr_number, body))
        return self._comment(900 + len(self.posts), body)

    def _ensure(self, claim, text):
        return review_dispatch._ensure_verdict_posted(
            store=self.store,
            task=self.task,
            task_id=TASK,
            claim=claim,
            text=text,
            login_resolver=lambda: LOGIN,
            root='/repo/executor',
            lister=lambda _pr: list(self.comments),
            poster=self._poster,
            clock=lambda: self.now,
            allowed=lambda: True,
        )

    def _assert_conflict(self, claim, text):
        with self.assertRaises(LLMToolError) as raised:
            self._ensure(claim, text)
        self.assertEqual(raised.exception.review_verdict_post_code, 'VERDICT_POST_CONFLICT')
        self.assertEqual(self.posts, [])

    def test_well_formed_ruling_is_ignored_and_later_verdict_posts_then_replays(self):
        v1_text = _verdict_text(version=1, verdict='FAIL', extra='Finding: F1 [High] a.py:1 bug')
        ruling = _ruling_text(review_version=1)
        v3_text = _verdict_text(version=3, extra='All findings resolved.')
        claim = self._claim(version=3, text=v3_text)
        self.comments = [self._comment(10, v1_text), self._comment(11, ruling)]

        first = self._ensure(claim, v3_text)
        self.assertEqual(first, {'state': 'POSTED', 'comment_id': 901})
        self.assertEqual(self.posts, [(PR, v3_text)])

        # Replay on the POSTED-receipt path reports the exact comment as already posted.
        self.comments.append(self._comment(901, v3_text))
        second = self._ensure(claim, v3_text)
        self.assertEqual(second, {'state': 'ALREADY_POSTED', 'comment_id': 901})
        self.assertEqual(len(self.posts), 1)

    def test_ruling_alone_does_not_match_or_conflict(self):
        v3_text = _verdict_text(version=3)
        ruling_comment = self._comment(11, _ruling_text())
        self.assertEqual(
            review_dispatch._find_posted_verdict(
                [ruling_comment], LOGIN, v3_text, _binding_line(), version=3, head=HEAD),
            (None, False, False))
        # Without a target version (task_advance reader) the ruling is still ignored.
        self.assertEqual(
            review_dispatch._find_posted_verdict(
                [ruling_comment], LOGIN, v3_text, _binding_line()),
            (None, False, False))

    def test_verdict_with_different_body_same_version_still_conflicts_beside_ruling(self):
        v3_text = _verdict_text(version=3, extra='All findings resolved.')
        v3_other = _verdict_text(version=3, extra='Different v3 text.')
        claim = self._claim(version=3, text=v3_text)
        self.comments = [self._comment(11, _ruling_text()), self._comment(12, v3_other)]
        self._assert_conflict(claim, v3_text)

    def test_malformed_ruling_with_binding_line_still_conflicts(self):
        v3_text = _verdict_text(version=3)
        good = _ruling_text()
        cases = (
            ('edited_ruling', self._comment(20, good, updated=EDITED)),
            ('two_ruling_lines', self._comment(21, good + '\nRuling: F2 UPHELD in prose')),
            ('missing_header', self._comment(22, '\n'.join([
                '<!-- activity: type=dispute_ruling actor=Codex target=PM status=UPHELD -->',
                _binding_line(),
                'No ruling header.',
            ]))),
            ('marker_status_mismatch', self._comment(23, _ruling_text().replace(
                'status=UPHELD', 'status=WITHDRAWN'))),
            ('ruling_with_verdict_line', self._comment(24, good + '\n'
                                                       f'Verdict: PASS | Version: v3 | HEAD: {HEAD}')),
            ('no_timestamps', {'id': 25, 'user': {'login': LOGIN}, 'body': good}),
            ('ruling_with_security_verdict_marker', self._comment(26, good + '\n'
                                                                  + SECURITY_MARKER)),
        )
        for label, comment in cases:
            with self.subTest(case=label):
                claim = self._claim(version=3, reviewer_task=f'reviewer-{label}', text=v3_text)
                self.comments = [comment]
                self._assert_conflict(claim, v3_text)

    def test_mixed_ruling_and_security_verdict_marker_conflicts(self):
        # Security v92 F1: a valid ruling marker, header and binding line followed
        # by a security_review_verdict marker is a malformed mixed comment.
        from llmtool import task_advance

        mixed = self._comment(40, _ruling_text() + '\n' + SECURITY_MARKER)
        # The task_advance ruling reader alone accepts it; the verdict matcher must not.
        self.assertTrue(task_advance._is_ruling_comment(mixed, mixed['body']))
        self.assertFalse(review_dispatch._is_pure_ruling_comment(
            task_advance, mixed, mixed['body']))
        v3_text = _verdict_text(version=3)
        for version in (3, None):
            with self.subTest(version=version):
                self.assertEqual(
                    review_dispatch._find_posted_verdict(
                        [mixed], LOGIN, v3_text, _binding_line(), version=version,
                        head=HEAD if version is not None else None),
                    (None, True, False))
        # A well-formed ruling is still recognised as pure.
        good = self._comment(41, _ruling_text())
        self.assertTrue(review_dispatch._is_pure_ruling_comment(
            task_advance, good, good['body']))

    def test_ruling_mentioning_security_verdict_in_free_text_is_pure(self):
        # Security v94 F1: a valid ruling whose explanation only mentions the text
        # security_review_verdict is a well-formed ruling, not a mixed comment.
        from llmtool import task_advance

        ruling = _ruling_text(extra='The security_review_verdict marker is unrelated.')
        comment = self._comment(50, ruling)
        self.assertTrue(task_advance._is_ruling_comment(comment, ruling))
        self.assertTrue(review_dispatch._is_pure_ruling_comment(task_advance, comment, ruling))
        v3_text = _verdict_text(version=3)
        for version in (3, None):
            with self.subTest(version=version):
                self.assertEqual(
                    review_dispatch._find_posted_verdict(
                        [comment], LOGIN, v3_text, _binding_line(), version=version,
                        head=HEAD if version is not None else None),
                    (None, False, False))

    def test_ruling_mentioning_security_verdict_does_not_block_later_verdict(self):
        ruling = _ruling_text(extra='The security_review_verdict marker is unrelated.')
        v3_text = _verdict_text(version=3, extra='All findings resolved.')
        claim = self._claim(version=3, text=v3_text)
        self.comments = [self._comment(51, ruling)]

        first = self._ensure(claim, v3_text)
        self.assertEqual(first, {'state': 'POSTED', 'comment_id': 901})
        self.assertEqual(self.posts, [(PR, v3_text)])

        self.comments.append(self._comment(901, v3_text))
        second = self._ensure(claim, v3_text)
        self.assertEqual(second, {'state': 'ALREADY_POSTED', 'comment_id': 901})
        self.assertEqual(len(self.posts), 1)

    def test_ruling_with_indented_security_verdict_marker_line_still_conflicts(self):
        # A real marker line stays refused even when indented (v92 F1 kept).
        from llmtool import task_advance

        mixed_body = _ruling_text() + '\n   ' + SECURITY_MARKER
        mixed = self._comment(52, mixed_body)
        self.assertFalse(review_dispatch._is_pure_ruling_comment(
            task_advance, mixed, mixed_body))
        v3_text = _verdict_text(version=3)
        claim = self._claim(version=3, text=v3_text)
        self.comments = [mixed]
        self._assert_conflict(claim, v3_text)

    def test_ruling_by_other_login_is_ignored_as_before(self):
        v3_text = _verdict_text(version=3)
        claim = self._claim(version=3, text=v3_text)
        malformed = '\n'.join([
            '<!-- activity: type=dispute_ruling actor=Codex target=PM status=UPHELD -->',
            _binding_line(),
        ])
        self.comments = [self._comment(30, malformed, login='someone-else')]
        self.assertEqual(self._ensure(claim, v3_text), {'state': 'POSTED', 'comment_id': 901})

    def test_ruling_matcher_unchanged_with_verdict_present(self):
        ruling = _ruling_text(review_version=1)
        v3_text = _verdict_text(version=3)
        comments = [self._comment(11, ruling), self._comment(12, v3_text)]
        match, conflict, duplicate = review_dispatch._find_posted_ruling(
            comments, LOGIN, ruling, _binding_line(),
            finding_id='F1', pr=PR, head=HEAD, review_version=1)
        self.assertEqual(match, comments[0])
        self.assertFalse(conflict)
        self.assertFalse(duplicate)

        other = _ruling_text(review_version=1, extra='Another reasoning.')
        match, conflict, duplicate = review_dispatch._find_posted_ruling(
            [self._comment(13, other)], LOGIN, ruling, _binding_line(),
            finding_id='F1', pr=PR, head=HEAD, review_version=1)
        self.assertIsNone(match)
        self.assertTrue(conflict)
        self.assertFalse(duplicate)


if __name__ == '__main__':
    unittest.main()
