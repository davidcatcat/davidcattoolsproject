"""Tests for the Python version support label.

Tests for ``llmtool.python_support_label`` and the floor consistency check
from issue #2793. The label function is pure, so the label tests call it
directly: no subprocess, no network, no file I/O; refusal is verified
with the real function while ``builtins.open`` is patched to fail, so any
I/O attempt is caught. A second test class reads requires-python from the
pyproject.toml located relative to this test file (no tomllib, so it runs
on Python 3.9) and checks the floor the label module uses; a missing or
malformed requires-python fails with a clear message, never skips.
"""

import builtins
import os
import re
import unittest
from unittest import mock

from llmtool.python_support_label import TESTED_VERSIONS, python_support_label

# The single source of truth for the Python floor (issue #2793): the
# requires-python key in the pyproject.toml next to this tests/ directory.
_PYPROJECT = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir, 'pyproject.toml')
_FLOOR_RE = re.compile(r'^\s*requires-python\s*=\s*">=3\.(\d+)"\s*$')


def _pyproject_floor_version():
    """Read the ``>=3.N`` floor from pyproject.toml (Python 3.9 friendly).

    No tomllib is needed: the key is read with one line-anchored regular
    expression. A missing file, a missing key or any other value shape
    fails the caller with a clear message; nothing here skips.
    """
    if not os.path.isfile(_PYPROJECT):
        raise AssertionError(
            'pyproject.toml not found at %r; the floor test must fail, '
            'never skip' % _PYPROJECT)
    with open(_PYPROJECT, 'r', encoding='utf-8') as handle:
        for line in handle:
            match = _FLOOR_RE.match(line)
            if match:
                return (3, int(match.group(1)))
    raise AssertionError(
        'requires-python is missing from %r or is not of the form '
        '">=3.N"' % _PYPROJECT)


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


class PyprojectFloorConsistencyTest(unittest.TestCase):
    """The pyproject.toml floor and the label floor agree (issue #2793)."""

    def test_pyproject_floor_has_the_required_shape(self):
        _pyproject_floor_version()

    def test_floor_label_is_not_too_old(self):
        major, minor = _pyproject_floor_version()
        self.assertNotEqual(python_support_label(major, minor), 'TOO_OLD')

    def test_minor_just_below_the_floor_is_too_old(self):
        major, minor = _pyproject_floor_version()
        self.assertEqual(python_support_label(major, minor - 1), 'TOO_OLD')


if __name__ == '__main__':
    unittest.main()
