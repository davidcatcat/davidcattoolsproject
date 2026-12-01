"""Tests for the Python version support label.

Tests for ``llmtool.python_support_label`` and the floor consistency check
from issue #2793. The label function is pure, so the label tests call it
directly: no subprocess, no network, no file I/O; refusal is verified
with the real function while ``builtins.open`` is patched to fail, so any
I/O attempt is caught. A second test class reads the requires-python key
of the [project] table from the pyproject.toml located relative to this
test file (no tomllib, so it runs on Python 3.9) and checks the floor the
label module uses; a missing table, a missing key or a malformed value
fails with a clear message, never skips.
"""

import builtins
import os
import re
import unittest
from unittest import mock

from llmtool.python_support_label import TESTED_VERSIONS, python_support_label

# The single source of truth for the Python floor (issue #2793): the
# requires-python key of the [project] table in the pyproject.toml next
# to this tests/ directory.
_PYPROJECT = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir, 'pyproject.toml')
# A table header such as [project] starts at column 0; a key line names
# its bare key first, so requires-python never matches a prefixed key.
_SECTION_RE = re.compile(r'^\[(\S+)\]\s*$')
_KEY_RE = re.compile(r'^\s*requires-python\s*=')
_FLOOR_RE = re.compile(r'^\s*requires-python\s*=\s*">=3\.(\d+)"\s*$')


def _pyproject_floor_version(lines=None):
    """Read the ``>=3.N`` floor from pyproject.toml (Python 3.9 friendly).

    No tomllib is needed: the lines are scanned and only a
    ``requires-python`` key inside the ``[project]`` table is accepted, so
    a same-named key under any other table cannot mask a missing project
    floor. ``lines`` may be passed as pre-read lines (used by tests). A
    missing file, a missing [project] table, a missing or duplicated key,
    or any other value shape fails the caller with a clear message;
    nothing here skips.
    """
    if lines is None:
        if not os.path.isfile(_PYPROJECT):
            raise AssertionError(
                'pyproject.toml not found at %r; the floor test must '
                'fail, never skip' % _PYPROJECT)
        with open(_PYPROJECT, 'r', encoding='utf-8') as handle:
            lines = handle.readlines()
    project_start = None
    project_end = len(lines)
    for index, line in enumerate(lines):
        match = _SECTION_RE.match(line)
        if match:
            if project_start is None:
                # Only the [project] header opens the window; earlier
                # table headers (e.g. [build-system]) are skipped.
                if match.group(1) == 'project':
                    project_start = index
            else:
                project_end = index
                break
    if project_start is None:
        raise AssertionError(
            'the [project] table is missing from %r; the floor test must '
            'fail, never skip' % _PYPROJECT)
    keys = [line for line in lines[project_start + 1:project_end]
            if _KEY_RE.match(line)]
    if not keys:
        raise AssertionError(
            'requires-python is missing from the [project] table of %r; '
            'the floor test must fail, never skip' % _PYPROJECT)
    if len(keys) > 1:
        raise AssertionError(
            'requires-python appears more than once in the [project] '
            'table of %r; expected exactly one key' % _PYPROJECT)
    match = _FLOOR_RE.match(keys[0])
    if not match:
        raise AssertionError(
            'requires-python in the [project] table of %r is not of the '
            'form ">=3.N": %r' % (_PYPROJECT, keys[0].strip()))
    return (3, int(match.group(1)))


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

    def test_key_outside_the_project_table_does_not_mask_the_floor(self):
        # A requires-python key under any other table must not stand in
        # for the [project] key (issue #2793, blocking finding F1).
        masked = (
            '[project]\n'
            'name = "llmtool"\n'
            '[tool.example]\n'
            'requires-python = ">=3.10"\n'
        ).splitlines(keepends=True)
        with self.assertRaises(AssertionError):
            _pyproject_floor_version(masked)
        # And the [project] table is the only table the helper reads.
        lines = (
            '[tool.example]\n'
            'requires-python = ">=3.10"\n'
            '[project]\n'
            'requires-python = ">=3.9"\n'
        ).splitlines(keepends=True)
        self.assertEqual(_pyproject_floor_version(lines), (3, 9))

    def test_malformed_floor_fails_with_a_clear_message(self):
        for bad in ('>=3', '>=3.9.1', '3.9', '>= 3.9', '>=3.x'):
            lines = ('[project]\n'
                     'requires-python = "%s"\n' % bad
                     ).splitlines(keepends=True)
            with self.assertRaises(AssertionError) as context:
                _pyproject_floor_version(lines)
            self.assertIn('requires-python', str(context.exception))


if __name__ == '__main__':
    unittest.main()
