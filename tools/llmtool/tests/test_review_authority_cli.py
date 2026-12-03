"""#3339 tests for llmtool.review_authority_cli.

Pins the behaviour of ``run_review_authority_check`` and
``add_review_authority_parser`` against synthetic values only: no real host
file is read, no subprocess is started and no network is used.
``read_host_file`` and ``envelope`` are patched at the ``review_authority_cli``
module, so the real host-file reader never runs and the envelope contract
(status BLOCKED, authorized False) is pinned explicitly.
"""

import argparse
import io
import json
import unittest
from unittest import mock

from llmtool import review_authority_cli


_SHA = 'deadbeef' * 8
_HOST = 'example.invalid'
_SUCCESS_CODE = 'REVIEW_HOST_STRUCTURE_VALID'
_FALLBACK_CODE = 'REVIEW_HOST_POLICY_INVALID'
_REVIEW_CODE = 'REVIEW_HOST_PIN_MISMATCH'


class _ReviewCodeError(Exception):
    """Synthetic host-policy exception carrying a review_code attribute."""

    review_code = _REVIEW_CODE


def _build_parser():
    root = argparse.ArgumentParser(prog='llmtool-test')
    sub = root.add_subparsers(dest='command', required=True)
    review_authority_cli.add_review_authority_parser(sub)
    return root


def parse_check(argv):
    """Parse one ``review-authority check`` argv; None if argparse refused it."""
    try:
        return _build_parser().parse_args(argv)
    except SystemExit:
        return None


def run_check(argv, read_host_file):
    """Parse argv, run the check with read_host_file patched and capture stdout."""
    args = parse_check(argv)
    self_out = io.StringIO()
    with mock.patch.object(review_authority_cli, 'read_host_file', read_host_file):
        with mock.patch('builtins.print', new=lambda *a, **k: self_out.write(a[0])):
            code = review_authority_cli.run_review_authority_check(args)
    return code, self_out.getvalue()


class RunReviewAuthorityCheckTest(unittest.TestCase):
    def test_success_prints_envelope_and_returns_zero(self):
        envelope = mock.Mock(
            return_value={'code': _SUCCESS_CODE,
                          'structural_validation': 'SUCCESS',
                          'host_digest': _SHA,
                          'published_pin_validation': 'NOT_VERIFIED',
                          'status': 'BLOCKED',
                          'authorized': False})
        reader = mock.Mock(return_value=({}, _SHA))
        argv = ['review-authority', 'check', '--host', _HOST, '--json']
        with mock.patch.object(review_authority_cli, 'envelope', envelope):
            code, out = run_check(argv, reader)
        self.assertEqual(0, code)
        result = json.loads(out)
        self.assertEqual(_SUCCESS_CODE, result['code'])
        self.assertEqual('SUCCESS', result['structural_validation'])
        self.assertEqual(_SHA, result['host_digest'])
        self.assertEqual('NOT_VERIFIED', result['published_pin_validation'])
        self.assertEqual('BLOCKED', result['status'])
        self.assertFalse(result['authorized'])
        # The host argument reaches the (patched) reader, and the envelope is
        # built from the returned sha with the four pinned keys.
        reader.assert_called_once_with(_HOST)
        envelope.assert_called_once_with(
            _SUCCESS_CODE, structural_validation='SUCCESS', host_digest=_SHA,
            published_pin_validation='NOT_VERIFIED')

    def test_output_is_a_single_compact_sorted_key_json_line(self):
        envelope = mock.Mock(
            return_value={'code': _SUCCESS_CODE,
                          'structural_validation': 'SUCCESS',
                          'host_digest': _SHA,
                          'published_pin_validation': 'NOT_VERIFIED',
                          'status': 'BLOCKED',
                          'authorized': False})
        argv = ['review-authority', 'check', '--host', _HOST, '--json']
        with mock.patch.object(review_authority_cli, 'envelope', envelope):
            code, out = run_check(argv, mock.Mock(return_value=({}, _SHA)))
        self.assertEqual(0, code)
        # Exactly one line, no surrounding whitespace or embedded newline.
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertEqual(out.strip(), out)
        result = json.loads(out)
        # Compact separators and sorted keys reproduce the printed line exactly.
        self.assertEqual(
            out, json.dumps(result, sort_keys=True, separators=(',', ':')))

    def test_exception_with_review_code_uses_it_and_returns_two(self):
        envelope = mock.Mock(return_value={'code': _REVIEW_CODE,
                                           'status': 'BLOCKED',
                                           'authorized': False})
        argv = ['review-authority', 'check', '--host', _HOST, '--json']
        with mock.patch.object(review_authority_cli, 'envelope', envelope):
            code, out = run_check(
                argv, mock.Mock(side_effect=_ReviewCodeError('synthetic failure')))
        self.assertEqual(2, code)
        self.assertEqual(_REVIEW_CODE, json.loads(out)['code'])
        envelope.assert_called_once_with(_REVIEW_CODE)

    def test_plain_exception_falls_back_to_policy_code_and_returns_two(self):
        envelope = mock.Mock(return_value={'code': _FALLBACK_CODE,
                                           'status': 'BLOCKED',
                                           'authorized': False})
        argv = ['review-authority', 'check', '--host', _HOST, '--json']
        with mock.patch.object(review_authority_cli, 'envelope', envelope):
            code, out = run_check(
                argv, mock.Mock(side_effect=RuntimeError('synthetic failure')))
        self.assertEqual(2, code)
        self.assertEqual(_FALLBACK_CODE, json.loads(out)['code'])
        envelope.assert_called_once_with(_FALLBACK_CODE)


class ReviewAuthorityParserTest(unittest.TestCase):
    def test_check_action_parses_required_options(self):
        args = parse_check(['review-authority', 'check', '--host', _HOST, '--json'])
        self.assertIsNotNone(args)
        self.assertEqual('review-authority', args.command)
        self.assertEqual('check', args.action)
        self.assertEqual(_HOST, args.host)
        self.assertTrue(args.json)

    def test_missing_host_is_refused(self):
        self.assertIsNone(parse_check(['review-authority', 'check', '--json']))

    def test_missing_json_flag_is_refused(self):
        self.assertIsNone(
            parse_check(['review-authority', 'check', '--host', _HOST]))


if __name__ == '__main__':
    unittest.main()
