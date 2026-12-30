"""#5182: an authorization scheme word whose value comes from a variable.

The Developer diff screen lets an added Python line through when syntax proves
that only the scheme word is written and the value is a name, an attribute or
a call without a literal. Anything else keeps the shared screen's refusal.

Test data rule (Owner #763 A): this is a test of the sensitive screen. Every
value is a synthetic plain word placed at run time; no credential is used.
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import developer_diff_screen
from llmtool.task_submission_cli import (
    _added_diff_content, _strict_developer_output_rejection)
from llmtool.test_output_excerpts import _emitted_sensitive

CODE = 'DEVELOPER_OUTPUT_SENSITIVE'
PY = 'pkg/mod.py'
WORDS = ('Bear' + 'er', 'bas' + 'ic')
CALL_SOURCE = ('def run(other):\n'
               '    result = load(\n'
               '        other,\n'
               '    )\n'
               '    return result\n')


def _fill(text, word=WORDS[0]):
    """Put the scheme word at each ``@`` of a line template."""
    return text.replace('@', word)


def _diff(lines, path=PY):
    return (f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n'
            f'@@ -1 +1,{len(lines)} @@\n-previous_line\n'
            + ''.join('+' + line + '\n' for line in lines))


def _insert_diff(source, after, line):
    """Insert one line after 1-based line ``after``, with one context line."""
    old = source.splitlines()
    return (f'diff --git a/{PY} b/{PY}\n--- a/{PY}\n+++ b/{PY}\n'
            f'@@ -{after},2 +{after},3 @@\n {old[after - 1]}\n+{line}\n {old[after]}\n')


class SchemeWordTests(unittest.TestCase):
    def _check(self, value, refused, source=None, path=PY):
        # The shared screen matches every case, so a release is a real one.
        self.assertTrue(_emitted_sensitive(_added_diff_content(value)))
        self.assertEqual(_strict_developer_output_rejection(
            value, [path], sources=None if source is None else (lambda _path: source)),
            CODE if refused else None)

    def test_both_forms_are_released_in_a_whole_statement(self):
        for word in WORDS:
            for form in ('"@ " + other', '"@ " + self.other', "'@ ' + load(other, flag=True)",
                         'f"@ {other}"', 'f"@ {self.other}"', "f'@ {load(other)}'"):
                with self.subTest(word=word, form=form):
                    self._check(_diff([_fill(f'send(headers={{"A": {form}}})', word)]), False)

    def test_both_forms_are_released_in_part_of_a_statement(self):
        for form in ('"@ " + other', 'f"@ {other}"'):
            value = _insert_diff(CALL_SOURCE, 3, _fill(f'        label={form},'))
            with self.subTest(form=form):
                self._check(value, False, CALL_SOURCE)
                self._check(value, True)
                self._check(value, True, CALL_SOURCE.replace('other,', 'first,'))
                self._check(value, True, CALL_SOURCE + 'broken = (\n')

    def test_any_written_value_is_refused(self):
        for form in (
                # More text after the scheme word in the same text.
                '"@ zq" + other', 'f"@ zq{other}"', 'f"@ {other}zq"', '"@ " "zq" + other',
                # A literal as the value or inside a call.
                '"@ " + "zq"', '"@ " + b"zq"', '"@ " + 7', 'f"@ {7}"', "f\"@ {'zq'}\"",
                '"@ " + load("zq")', '"@ " + load(7)', '"@ " + load(f"{other}")',
                'f"@ {load(7)}"', "f\"@ {load('zq')}\"",
                # Another kind of value.
                '"@ " + (other or "zq")', '"@ " + other[0]', '"@ " % other',
                # A further text joined to the result.
                '"@ " + other + "zq"', 'f"@ {other}" + "zq"', 'f"@ {other}" "zq"',
                '("@ " + other if other else other) + "zq"', '"zq" + ("@ " + other)',
                # A format instruction or conversion.
                'f"@ {other:zq}"', 'f"@ {other:>7}"', 'f"@ {other!r}"'):
            with self.subTest(form=form):
                self._check(_diff([_fill('head = ' + form)]), True)

    def test_text_joined_on_an_unchanged_line_is_refused(self):
        # The added line alone parses as a whole statement; only the complete
        # file shows what the unchanged lines around it join to it.
        for form in ('"@ " + other', 'f"@ {other}"'):
            line = '    ' + _fill(form)
            for before, after, refused in (
                    ('', '', False), ('', '    + "zq"\n', True), ('    "zq" +\n', '', True)):
                source = 'head = (\n' + before + after + ')\nlast = 1\n'
                with self.subTest(form=form, before=before, after=after):
                    self._check(_insert_diff(source, 2 if before else 1, line), refused, source)
        source = 'head = (\n    "zq"\n)\n'
        self._check(_insert_diff(source, 1, _fill('    f"@ {other}"')), True, source)
        source = 'head = "zq" + \\\n\nlast = 1\n'
        self._check(_insert_diff(source, 1, _fill('"@ " + other')), True, source)

    def test_other_places_are_refused(self):
        form = _fill('"@ " + other')
        for lines in ([f'# {form}'], [f"note = '{form}'"], ['note = """', form, '"""'],
                      [_fill('head = "A: @ " + other')], [_fill('head = f"A: @ {other}"')]):
            with self.subTest(lines=lines):
                self._check(_diff(lines), True)
        self._check(_diff([f'head = {form}'], 'pkg/mod.js'), True, path='pkg/mod.js')

    def test_only_the_proven_match_is_removed(self):
        good = _fill('head = "@ " + other')
        self._check(_diff([good, good]), False)
        self._check(_diff([good, _fill('head = "@ zq"')]), True)
        self._check(_diff([good + _fill('  # @ zq')]), True)

    def test_unknown_earlier_lines_or_parser_failure_is_refused(self):
        line = _fill('head = "@ " + other')
        source = 'x = 1\nx = 2\nx = 3\n'
        value = _insert_diff(source, 2, line)
        self._check(value, False, source)
        self._check(value, True)
        self._check(_diff([line, 'broken = (']), True)
        with mock.patch.object(developer_diff_screen.ast, 'parse', side_effect=RecursionError):
            self._check(value, True, source)


if __name__ == '__main__':
    unittest.main()
