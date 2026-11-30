"""Tests for llmtool/npm_integrity.py: parse_npm_integrity.

Every value is a small synthetic string built in this module; no package,
owner, repository or credential value appears here. Refusal cases assert
only the fixed code and that the refusal is not the input value.
"""

import base64
import unittest

from llmtool import npm_integrity
from llmtool.npm_integrity import (NPM_INTEGRITY_INVALID_BASE64,
                                   NPM_INTEGRITY_MALFORMED,
                                   NPM_INTEGRITY_MISSING_PREFIX,
                                   NPM_INTEGRITY_UNSUPPORTED_ALGORITHM,
                                   NPM_INTEGRITY_WRONG_LENGTH,
                                   parse_npm_integrity)

_SHA512_64 = base64.b64encode(bytes(range(64))).decode('ascii')


def b64(data):
    """Return the standard base64 text of one bytes object."""
    return base64.b64encode(data).decode('ascii')


class ParseNpmIntegrityTest(unittest.TestCase):
    def test_valid_sha512_returns_algorithm_and_length_64(self):
        self.assertEqual(
            parse_npm_integrity('sha512-' + _SHA512_64), ('sha512', 64))

    def test_non_string_value_is_malformed(self):
        self.assertEqual(parse_npm_integrity(None), NPM_INTEGRITY_MALFORMED)
        self.assertEqual(parse_npm_integrity(b'sha512-' + base64.b64encode(bytes(64))),
                         NPM_INTEGRITY_MALFORMED)
        self.assertEqual(parse_npm_integrity({'a': 1}),
                         NPM_INTEGRITY_MALFORMED)

    def test_missing_prefix_is_refused(self):
        self.assertEqual(parse_npm_integrity(_SHA512_64),
                         NPM_INTEGRITY_MISSING_PREFIX)
        self.assertEqual(parse_npm_integrity(''),
                         NPM_INTEGRITY_MISSING_PREFIX)
        self.assertEqual(parse_npm_integrity('-' + _SHA512_64),
                         NPM_INTEGRITY_MISSING_PREFIX)
        self.assertEqual(parse_npm_integrity('-'),
                         NPM_INTEGRITY_MISSING_PREFIX)

    def test_other_algorithms_are_refused(self):
        for name in ('sha256', 'sha384', 'sha5122', 'SHA512', 'sha5120'):
            self.assertEqual(
                parse_npm_integrity(name + '-' + _SHA512_64),
                NPM_INTEGRITY_UNSUPPORTED_ALGORITHM, name)

    def test_invalid_base64_is_refused(self):
        cases = (
            'sha512-',                      # empty digest
            'sha512-@@@',                    # non-alphabet character
            'sha512-abc',                    # length not a multiple of four
            'sha512-abcde',                  # length not a multiple of four
            'sha512-' + b64(bytes(64)) + '=',  # padding in the wrong place
            'sha512-abc=d',                  # padding character mid-text
            'sha512-abc=d====',              # too much padding
            'sha512-abc/def',                # delimiter in the wrong place
            'sha512-A==',                    # one data char cannot take two '='
        )
        for case in cases:
            self.assertEqual(parse_npm_integrity(case),
                             NPM_INTEGRITY_INVALID_BASE64, case)

    def test_wrong_decoded_length_is_refused(self):
        for size in (1, 31, 32, 63, 65):
            self.assertEqual(
                parse_npm_integrity('sha512-' + b64(bytes(size))),
                NPM_INTEGRITY_WRONG_LENGTH, size)

    def test_refusal_never_repeats_the_input_value(self):
        inputs = (
            'sha512-' + _SHA512_64,
            _SHA512_64,
            '',
            'sha256-' + _SHA512_64,
            'sha512-@@@',
            'sha512-' + b64(bytes(32)),
        )
        for value in inputs:
            self.assertNotEqual(parse_npm_integrity(value), value, value)

    def test_fixed_codes_are_distinct(self):
        codes = frozenset((NPM_INTEGRITY_MALFORMED,
                           NPM_INTEGRITY_MISSING_PREFIX,
                           NPM_INTEGRITY_UNSUPPORTED_ALGORITHM,
                           NPM_INTEGRITY_INVALID_BASE64,
                           NPM_INTEGRITY_WRONG_LENGTH))
        self.assertEqual(len(codes), 5)
        for code in codes:
            self.assertNotEqual(code, ('sha512', 64), code)


if __name__ == '__main__':
    unittest.main()
