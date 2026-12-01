"""Tests for llmtool.launcher_remediation.remediation_line.

Each known launcher refusal code maps to one plain-English remediation
line under 120 characters that names no path, no found version and no
environment value. Any other code and any non-string input refuse with a
fixed code. The mapping is pure: no I/O, no environment read.

Issue #2793 ties the floor into the tests: every remediation line that
names a Python version must name exactly the requires-python floor of the
[project] table in the pyproject.toml next to this tests/ directory (the
same source of truth test_python_support_label checks, read the same
way).
"""

import os
import re
import unittest
from unittest import mock

from llmtool import launcher_remediation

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
_PYTHON_VERSION_RE = re.compile(r'Python (\d+(?:\.\d+)*)')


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


LINES = {
    'LLMTOOL_PYTHON_INVALID': (
        'LLMTOOL_PYTHON is not an absolute path to a usable Python 3.9 or '
        'newer; fix it or unset it.'
    ),
    'LLMTOOL_PYTHON_NOT_FOUND': (
        'Install Python 3.9 or newer and make python3 available on PATH.'
    ),
    'LLMTOOL_CORE_MISSING': (
        'The installed llmtool package is incomplete; reinstall llmtool.'
    ),
    'LLMTOOL_PYTHON_DEPENDENCY_MISSING': (
        'A bundled dependency could not be loaded; reinstall llmtool.'
    ),
}


class LauncherRemediationTest(unittest.TestCase):
    def test_each_known_code_yields_its_line(self):
        for code, line in LINES.items():
            self.assertEqual(launcher_remediation.remediation_line(code),
                             line, code)

    def test_lines_are_under_120_characters(self):
        for code, line in LINES.items():
            self.assertLess(len(line), 120, code)

    def test_lines_name_no_path_found_version_or_environment_value(self):
        for code, line in LINES.items():
            self.assertNotIn('/', line, code)
            self.assertNotIn('\\', line, code)

    def test_result_does_not_echo_the_environment(self):
        # The mapping is pure: an environment value that looks exactly like
        # the thing the invalid-code line warns about must never leak in.
        with mock.patch.dict(os.environ, {
                'LLMTOOL_PYTHON': '/Users/example/.venv/bin/python3.8'}):
            for code, line in LINES.items():
                self.assertEqual(launcher_remediation.remediation_line(code),
                                 line, code)

    def test_other_codes_refuse_with_the_fixed_code(self):
        for code in ('', 'LLMTOOL_BOGUS', 'llmtool_python_invalid',
                     'LLMTOOL_PYTHON_INVALID '):
            self.assertEqual(launcher_remediation.remediation_line(code),
                             launcher_remediation.UNKNOWN_CODE, code)
        self.assertEqual(launcher_remediation.UNKNOWN_CODE,
                         'LLMTOOL_REMEDIATION_UNKNOWN_CODE')

    def test_non_string_input_refuses_with_the_fixed_code(self):
        for value in (None, 0, 42, b'LLMTOOL_CORE_MISSING', [],
                      {'LLMTOOL_CORE_MISSING': 1}):
            self.assertEqual(launcher_remediation.remediation_line(value),
                             launcher_remediation.UNKNOWN_CODE, repr(value))

    def test_lines_naming_python_name_exactly_the_pyproject_floor(self):
        # Issue #2793: every remediation line that names a Python version
        # names exactly the requires-python floor from pyproject.toml.
        major, minor = _pyproject_floor_version()
        floor = '%d.%d' % (major, minor)
        named = 0
        for code, line in LINES.items():
            for match in _PYTHON_VERSION_RE.finditer(line):
                named += 1
                self.assertEqual(match.group(1), floor, code)
        self.assertGreater(named, 0, 'no line names a Python version')


if __name__ == '__main__':
    unittest.main()
