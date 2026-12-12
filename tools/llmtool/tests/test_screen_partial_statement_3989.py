"""#3989: an added line that is only part of a Python statement.

The Developer diff screen releases a keyword-shaped added line only when Python
syntax proves it is plain code. When the added lines are not a whole statement
alone, the proof uses the complete new file, rebuilt from the diff and the
file's earlier lines.

Test data rule (Owner #763 A): this is a test of the sensitive screen. Every
value is synthetic plain code assembled at run time; no credential is used.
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
KW = 'to' + 'ken'
PW = 'pass' + 'word'
SC = 'sec' + 'ret'
VALUE = 'zq' + 'xv' * 6

HEADER_SOURCE = (
    '"""Module docstring."""\n'
    '\n'
    '\n'
    'def load(other):\n'
    '    return other\n'
    '\n'
    '\n'
    'def run(other):\n'
    '    first = load(other)\n'
    '    return first\n'
)
CALL_SOURCE = (
    'def run(other, first):\n'
    '    result = load(\n'
    '        other,\n'
    '        first,\n'
    '    )\n'
    '    return result\n'
)


def _change_diff(source, at, removed, added, path=PY):
    """Git-shaped diff replacing ``removed`` lines from 1-based line ``at``."""
    old = source.split('\n')[:-1]
    first = at - 1
    before = old[max(0, first - 3):first]
    gone = old[first:first + removed]
    after = old[first + removed:first + removed + 3]
    start = first - len(before) + 1
    return (f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n'
            f'@@ -{start},{len(before) + removed + len(after)} '
            f'+{start},{len(before) + len(added) + len(after)} @@\n'
            + ''.join(' ' + line + '\n' for line in before)
            + ''.join('-' + line + '\n' for line in gone)
            + ''.join('+' + line + '\n' for line in added)
            + ''.join(' ' + line + '\n' for line in after))


def _header_diff(header):
    return _change_diff(HEADER_SOURCE, 8, 1, [header])


def _call_diff(line):
    return _change_diff(CALL_SOURCE, 5, 0, [line])


HEADER = f'def run(other, {KW}=load):'
ARGUMENT = f'        {KW}=other.value,'


def _rejection(value, source):
    return _strict_developer_output_rejection(
        value, [PY], sources=None if source is None else (lambda path: source))


class PartialStatementReleaseTests(unittest.TestCase):
    def test_changed_header_with_unchanged_body_is_released(self):
        value = _header_diff(HEADER)
        self.assertTrue(_emitted_sensitive(_added_diff_content(value)))
        # The header alone is not a whole statement, so it has no block proof.
        self.assertEqual(_rejection(_change_diff('x = 1\n', 1, 1, [HEADER]), 'x = 1\n'), CODE)
        self.assertIsNone(_rejection(value, HEADER_SOURCE))
        self.assertFalse(developer_diff_sensitive(
            value, _added_diff_content(value), _patch_paths, lambda path: HEADER_SOURCE))

    def test_added_argument_inside_existing_call_is_released(self):
        value = _call_diff(ARGUMENT)
        self.assertTrue(_emitted_sensitive(_added_diff_content(value)))
        self.assertIsNone(_rejection(value, CALL_SOURCE))
        # Alone, the same line is an assignment of a tuple, which is refused.
        self.assertEqual(_rejection(_change_diff('x = 1\n', 1, 1, [ARGUMENT]), 'x = 1\n'), CODE)


class PartialStatementRefusalTests(unittest.TestCase):
    def _cases(self):
        return ((_header_diff(HEADER), HEADER_SOURCE, 'first = load(other)'),
                (_call_diff(ARGUMENT), CALL_SOURCE, 'result = load('))

    def test_unavailable_earlier_lines_keep_the_refusal(self):
        def missing(path):
            raise KeyError(path)
        for value, _source, _line in self._cases():
            with self.subTest(value=value.splitlines()[4]):
                self.assertEqual(_rejection(value, None), CODE)
                self.assertEqual(_strict_developer_output_rejection(
                    value, [PY], sources=missing), CODE)

    def test_earlier_lines_that_do_not_match_the_diff_keep_the_refusal(self):
        for value, source, line in self._cases():
            for other in (source.replace(line, line + '  # changed'),
                          'x = 1\n' + source, ''):
                with self.subTest(value=value.splitlines()[4], lines=len(other.splitlines())):
                    self.assertEqual(_rejection(value, other), CODE)

    def test_complete_file_that_does_not_parse_keeps_the_refusal(self):
        for value, source, _line in self._cases():
            with self.subTest(value=value.splitlines()[4]):
                self.assertIsNone(_rejection(value, source))
                self.assertEqual(_rejection(value, source + 'broken = (\n'), CODE)


def _param_source(opening, tail):
    return ('def run(\n'
            '    other,\n'
            f'    mode={opening}\n'
            f'        {tail}\n'
            '):\n'
            '    return other\n')


class ValueInCompleteFileTests(unittest.TestCase):
    def test_literal_value_on_unchanged_line_is_refused(self):
        cases = (
            ('load(', 'other),', False),
            ('load(', f'"{VALUE}"),', True),
            ('load(', 'b"x"),', True),
            ('(', '7),', True),
            ('(', 'other),', False),
        )
        for opening, tail, refused in cases:
            source = _param_source(opening, tail)
            value = _change_diff(source, 3, 1, [f'    {KW}={opening}'])
            with self.subTest(opening=opening, refused=refused):
                self.assertNotIn(tail, _added_diff_content(value))
                self.assertEqual(_rejection(value, source), CODE if refused else None)

    def test_each_added_match_is_judged_alone(self):
        # The extra line above the header keeps the added block unparseable
        # alone, so every match here is judged in the complete file.
        released = _change_diff(HEADER_SOURCE, 8, 1, [f'{SC} = other', HEADER])
        self.assertIsNone(_rejection(released, HEADER_SOURCE))
        for extra in (f'{PW} = "{VALUE}"', f'# {SC} = other', f'{SC} = 7'):
            value = _change_diff(HEADER_SOURCE, 8, 1, [extra, HEADER])
            with self.subTest(extra=extra.strip()):
                self.assertEqual(_rejection(value, HEADER_SOURCE), CODE)


if __name__ == '__main__':
    unittest.main()
