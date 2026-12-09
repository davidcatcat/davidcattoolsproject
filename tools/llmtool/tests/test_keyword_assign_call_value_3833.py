"""#3833: release keyword assignments whose value is Python code, not a literal.

The release is limited to added lines of ``.py`` files in a Developer diff. A
call, a bare name and an attribute expression are admitted when the line holds
no value literal. Quoted strings, numbers and other literals keep the refusal.
A releasable match never lets another flagged line through: the diff is refused
unless every flagged line is proven releasable.

Keywords and values are assembled at run time so this module's own source does
not resemble text the screen refuses.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool.developer_diff_screen import developer_diff_sensitive
from llmtool.task_submission_cli import (
    _added_diff_content, _patch_paths, _strict_developer_output_rejection)
from llmtool.test_output_excerpts import _emitted_sensitive

CODE = 'DEVELOPER_OUTPUT_SENSITIVE'
PY = 'pkg/mod.py'
PYI = 'pkg/mod.pyi'
KW = 'to' + 'ken'
PW = 'pass' + 'word'
SC = 'sec' + 'ret'
VALUE = 'zq' + 'xv' * 6


def _diff(path, lines):
    return (f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n'
            f'@@ -1 +1,{len(lines)} @@\n-previous_line\n'
            + ''.join('+' + line + '\n' for line in lines))


def _rejection(path, lines):
    return _strict_developer_output_rejection(_diff(path, lines), [path])


class CodeValueAdmissionTests(unittest.TestCase):
    """A .py keyword assignment holding code is admitted, one test per form."""

    def test_call_value_is_admitted(self):
        self.assertIsNone(_rejection(PY, [f'{KW} = load_value(other, 3)']))

    def test_bare_name_value_is_admitted(self):
        self.assertIsNone(_rejection(PY, [f'{KW} = other']))

    def test_attribute_value_is_admitted(self):
        self.assertIsNone(_rejection(PY, [f'{KW} = self.other']))

    def test_direct_screen_admits_the_same_line(self):
        value = _diff(PY, [f'{KW} = other'])
        self.assertIs(developer_diff_sensitive(
            value, _added_diff_content(value), _patch_paths), False)

    def test_each_line_is_a_shared_screen_match(self):
        for line in (f'{KW} = load_value(other, 3)', f'{KW} = other',
                     f'{KW} = self.other'):
            with self.subTest(line=line):
                self.assertTrue(_emitted_sensitive(line))


class LiteralValueRefusalTests(unittest.TestCase):
    """A .py keyword assignment holding a literal keeps the refusal."""

    def test_quoted_string_value_is_refused(self):
        self.assertEqual(_rejection(PY, [f'{KW} = "{VALUE}"']), CODE)

    def test_short_quoted_value_is_refused(self):
        self.assertEqual(_rejection(PY, [f'{PW} = "x"']), CODE)

    def test_numeric_value_is_refused(self):
        self.assertEqual(_rejection(PY, [f'{SC} = 7']), CODE)

    def test_other_literal_values_are_refused(self):
        for line in (f'{KW} = [other]', f'{KW} = (other,)',
                     f'{KW} = {{other: 1}}', f'{SC} = b"x"'):
            with self.subTest(line=line):
                self.assertEqual(_rejection(PY, [line]), CODE)

    def test_literal_inside_a_call_is_refused(self):
        self.assertEqual(_rejection(PY, [f'{KW} = load_value("{VALUE}")']), CODE)


class NonPythonRefusalTests(unittest.TestCase):
    """The release is limited to .py files; every other path keeps the refusal."""

    def test_same_bare_name_line_is_refused_outside_py(self):
        for path in (PYI, 'deploy/app.yaml', 'conf/app.json', 'out/run.log',
                     'notes.txt', 'bin/run.sh'):
            with self.subTest(path=path):
                self.assertEqual(_rejection(path, [f'{KW} = other']), CODE)

    def test_stub_file_is_refused_by_the_direct_screen(self):
        value = _diff(PYI, [f'{KW} = other'])
        self.assertIs(developer_diff_sensitive(
            value, _added_diff_content(value), _patch_paths), True)


class PositiveResultKeptTests(unittest.TestCase):
    """One releasable match never admits another flagged added line (F1)."""

    def test_release_beside_a_refused_python_literal_still_refuses(self):
        lines = [f'{KW} = other', f'{PW} = "{VALUE}"']
        self.assertTrue(_emitted_sensitive('\n'.join(lines)))
        self.assertEqual(_rejection(PY, lines), CODE)

    def test_release_beside_a_refused_comment_line_still_refuses(self):
        lines = [f'{KW} = other', f'# {PW} = other']
        self.assertEqual(_rejection(PY, lines), CODE)

    def test_release_beside_a_refused_line_in_another_file_still_refuses(self):
        value = (_diff(PY, [f'{KW} = other']) +
                 _diff('pkg/two.py', [f'{SC} = "{VALUE}"']))
        self.assertEqual(
            _strict_developer_output_rejection(value, [PY, 'pkg/two.py']), CODE)

    def test_direct_screen_refuses_when_one_match_is_unproven(self):
        value = _diff(PY, [f'{KW} = other', f'{PW} = "{VALUE}"'])
        self.assertIs(developer_diff_sensitive(
            value, _added_diff_content(value), _patch_paths), True)


if __name__ == '__main__':
    unittest.main()
