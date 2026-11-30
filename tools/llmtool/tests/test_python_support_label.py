"""Tests for the Python version support label.

One test class for ``llmtool.python_support_label``. The label function is
pure, so the tests call it directly: no subprocess, no network, no file
I/O. Refusal is verified with the real function while ``builtins.open`` is
patched to fail, so any I/O attempt is caught.
"""

import builtins
import unittest
from unittest import mock

from llmtool.python_support_label import TESTED_VERSIONS, python_support_label


class PythonSupportLabelTest(unittest.TestCase):
    def test_version_ranges_yield_their_labels(self):
        # Too old: major is not 3, or 3.x with x below 9 (boundary 3.8).
        self.assertEqual(python_support_label(2, 7), 'TOO_OLD')
        self.assertEqual(python_support_label(0, 12), 'TOO_OLD')
        self.assertEqual(python_support_label(3, 8), 'TOO_OLD')
        self.assertEqual(python_support_label(4, 0), 'TOO_OLD')
        # Tested: exactly the versions CI runs (boundaries 3.9, 3.13, 3.14).
        self.assertEqual(python_support_label(3, 9), 'TESTED')
        self.assertEqual(python_support_label(3, 13), 'TESTED')
        self.assertEqual(python_support_label(3, 14), 'TESTED')
        # Untested but allowed: any other 3.x with x at least 9.
        self.assertEqual(python_support_label(3, 10), 'UNTESTED_ALLOWED')
        self.assertEqual(python_support_label(3, 12), 'UNTESTED_ALLOWED')
        self.assertEqual(python_support_label(3, 15), 'UNTESTED_ALLOWED')

    def test_tested_versions_are_written_as_one_constant(self):
        self.assertEqual(
            TESTED_VERSIONS, frozenset(((3, 9), (3, 13), (3, 14))))

    def test_invalid_input_refuses_with_a_fixed_code_showing_no_value(self):
        invalid = (
            ('3.9', 9),  # non-integer major
            (3, '9'),  # non-integer minor
            (3.9, 9),  # float, not an int
            (True, 9),  # boolean major
            (3, False),  # boolean minor
            (None, 9),  # not an integer at all
            (-1, 9),  # negative major
            (3, -9),  # negative minor
        )
        codes = set()
        for major, minor in invalid:
            code = python_support_label(major, minor)
            codes.add(code)
            for value in (major, minor):
                self.assertNotIn(str(value), code, code)
        self.assertEqual(codes, {'INVALID_INPUT'})

    def test_label_is_computed_without_any_io(self):
        def deny(*args, **kwargs):
            raise AssertionError('open() called; the label is not I/O free')

        with mock.patch.object(builtins, 'open', deny):
            self.assertEqual(python_support_label(3, 9), 'TESTED')
            self.assertEqual(python_support_label(3, 8), 'TOO_OLD')
            self.assertEqual(python_support_label('x', 9), 'INVALID_INPUT')


if __name__ == '__main__':
    unittest.main()
