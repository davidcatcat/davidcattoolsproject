"""#3380: direct unit tests pinning every outcome of dispute_arbiter.select_ruling."""

from pathlib import Path
import sys
import unittest

_TESTS_DIR = Path(__file__).resolve().parent
_LLMTOOL_DIR = _TESTS_DIR.parent
for _path in (str(_TESTS_DIR), str(_LLMTOOL_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from llmtool import dispute_arbiter, review_transcript  # noqa: E402
import test_dispute_arbiter_parse as tdap  # noqa: E402


def _select(texts, *, actor='Claude', binding_line=tdap.BINDING):
    return dispute_arbiter.select_ruling(
        texts,
        binding_line=binding_line,
        actor=actor,
        finding_id=tdap.FINDING,
        pr=tdap.PR,
        review_version=tdap.REVIEW_VERSION,
        head=tdap.HEAD,
    )


def _verdict_block(*, actor='Claude', status='PASS', version=tdap.REVIEW_VERSION,
                   head=tdap.HEAD, binding=tdap.BINDING):
    return (
        f'{review_transcript._MARKER}{actor} target=PM status={status} -->\n'
        f'Verdict: {status} | Version: v{version} | HEAD: {head}\n'
        f'{review_transcript._ACCEPT}\n'
        f'{binding}\n'
    )


class SelectRulingPinsTests(unittest.TestCase):
    def test_verdict_block_carrying_binding_line_refuses_output_invalid(self):
        verdict = _verdict_block()
        valid_ruling = tdap._ruling_text(actor='Claude')
        for texts in ([verdict], [valid_ruling, verdict]):
            with self.subTest(texts=len(texts)):
                self.assertEqual(
                    _select(texts),
                    ('DISPUTE_RULING_OUTPUT_INVALID', None, None),
                )

    def test_no_bound_ruling_block_refuses_missing(self):
        wrong_binding = tdap.BINDING.replace(tdap.TASK, 'f' * 32)
        for texts in (
            [],
            ['No ruling block here.'],
            [tdap._ruling_text(actor='Claude', binding=wrong_binding)],
        ):
            with self.subTest(texts=texts):
                self.assertEqual(
                    _select(texts),
                    ('ARBITER_RULING_MISSING', None, None),
                )

    def test_multiple_bound_ruling_blocks_refuse_ambiguous(self):
        upheld = tdap._ruling_text(actor='Claude', marker_status='UPHELD', header_outcome='UPHELD')
        withdrawn = tdap._ruling_text(actor='Claude', marker_status='WITHDRAWN', header_outcome='WITHDRAWN')
        for texts in (
            [upheld, upheld],
            [upheld, withdrawn],
            [f'{upheld}\n\n{withdrawn}'],
        ):
            with self.subTest(count=len(texts)):
                self.assertEqual(
                    _select(texts),
                    ('ARBITER_RULING_AMBIGUOUS', None, None),
                )

    def test_bound_block_refused_by_parse_ruling_gives_output_invalid(self):
        for bad_ruling in (
            tdap._ruling_text(actor='Codex'),
            tdap._ruling_text(actor='Claude', finding='F2'),
            tdap._ruling_text(actor='Claude', marker_status='UPHELD', header_outcome='WITHDRAWN'),
        ):
            with self.subTest(bad_ruling=bad_ruling.splitlines()[1]):
                self.assertEqual(
                    _select([bad_ruling], actor='Claude'),
                    ('DISPUTE_RULING_OUTPUT_INVALID', None, None),
                )

    def test_non_str_items_are_skipped(self):
        ruling = tdap._ruling_text(actor='Claude', marker_status='UPHELD', header_outcome='UPHELD')
        non_strs = [None, 42, b'bytes', ['nested'], {'text': ruling}]
        self.assertEqual(
            _select(non_strs + [ruling]),
            (None, ruling, 'UPHELD'),
        )
        self.assertEqual(
            _select(non_strs),
            ('ARBITER_RULING_MISSING', None, None),
        )

    def test_marker_inside_opened_code_fence_matches_review_transcript(self):
        ruling = tdap._ruling_text(actor='Claude', marker_status='WITHDRAWN', header_outcome='WITHDRAWN')
        fenced_ruling = f'Explanation:\n```markdown\n{ruling}\n```\nTrailing text outside fence.'
        self.assertEqual(
            _select([fenced_ruling]),
            (None, ruling, 'WITHDRAWN'),
        )

        # Closing fence before the binding line stops the block before the binding line.
        split_at = ruling.index(tdap.BINDING)
        early_closed = f'```\n{ruling[:split_at]}```\n{ruling[split_at:]}'
        self.assertEqual(
            _select([early_closed]),
            ('ARBITER_RULING_MISSING', None, None),
        )

        # A verdict marker closed by a fence before the binding line does not poison a valid ruling.
        fenced_verdict_only = (
            f'```\n{review_transcript._MARKER}Claude target=PM status=PASS -->\n'
            f'```\n{tdap.BINDING}\n'
        )
        self.assertEqual(
            _select([fenced_verdict_only, ruling]),
            (None, ruling, 'WITHDRAWN'),
        )

    def test_single_valid_bound_block_returns_block_and_outcome(self):
        for actor in ('Claude', 'Codex'):
            for outcome in ('UPHELD', 'WITHDRAWN'):
                ruling = tdap._ruling_text(
                    actor=actor,
                    marker_status=outcome,
                    header_outcome=outcome,
                )
                with self.subTest(actor=actor, outcome=outcome):
                    self.assertEqual(
                        _select([ruling], actor=actor),
                        (None, ruling, outcome),
                    )


if __name__ == '__main__':
    unittest.main()
