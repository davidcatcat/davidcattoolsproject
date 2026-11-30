"""Tests for llmtool.launcher_remediation.remediation_line.

Each known launcher refusal code maps to one plain-English remediation
line under 120 characters that names no path, no found version and no
environment value. Any other code and any non-string input refuse with a
fixed code. The mapping is pure: no I/O, no environment read.
"""

import os
import unittest
from unittest import mock

from llmtool import launcher_remediation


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


if __name__ == '__main__':
    unittest.main()
