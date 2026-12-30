"""#5182: a sensitive-sounding name in a check that assigns nothing.

The Developer diff screen lets an added Python line through when syntax proves
that the name only ends a statement header, is compared with a value that is
not written there, or is the last parameter of a lambda. Anything else keeps
the shared screen's refusal.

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
KW = 'to' + 'ken'
HEADERS = (
    'if @:', 'if self.@:', 'if not @:', 'if other == "zq" and @:', 'if other == @:',
    'if None is @:', 'while @:', 'while other or self.@:', 'for item in @:',
    'for item in self.@:', 'with @:', 'with load(other) as @:', 'with other, self.@:')
COMPARISONS = (
    '@ == other', 'self.@ == other', '@ == self.other', '@ == load(other, flag=first)',
    '@ == None', "@ == ''", 'other == @ == first')
LAMBDAS = (
    'lambda @: other', 'lambda first, @: load(first)', 'lambda *, @: other',
    'lambda *@: other', 'lambda **@: other', "lambda @: ''")
ASSIGNMENTS = (
    '@ = {}', 'other = {}', 'other.first = {}', 'other["zq"] = {}', 'other: load = {}',
    'other += {}', 'other, first = {}', 'other, first = load(first), {}', 'other = first = {}')
WRITTEN = ('"zq"', 'b"zq"', '7', 'load("zq")', 'load(b"zq")', 'load(7)')


def _fill(text):
    """Put the name at each ``@`` of a line template."""
    return text.replace('@', KW)


def _diff(lines, path=PY):
    return (f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n'
            f'@@ -1 +1,{len(lines)} @@\n-previous_line\n'
            + ''.join('+' + _fill(line) + '\n' for line in lines))


def _insert_diff(source, after, line):
    """Insert one line after 1-based line ``after``, with one context line."""
    old = source.splitlines()
    return (f'diff --git a/{PY} b/{PY}\n--- a/{PY}\n+++ b/{PY}\n'
            f'@@ -{after},2 +{after},3 @@\n {old[after - 1]}\n+{_fill(line)}\n {old[after]}\n')


class NameCheckTests(unittest.TestCase):
    def _check(self, value, refused, source=None, path=PY):
        # The shared screen matches every case, so a release is a real one.
        self.assertTrue(_emitted_sensitive(_added_diff_content(value)))
        self.assertEqual(_strict_developer_output_rejection(
            value, [path], sources=None if source is None else (lambda _path: source)),
            CODE if refused else None)

    def test_each_form_is_released_in_a_whole_statement(self):
        cases = [[header, '    pass'] for header in HEADERS]
        cases.append(['if other:', '    pass', 'elif @:', '    pass'])
        cases.extend([f'result = {form}'] for form in COMPARISONS + LAMBDAS)
        for lines in cases:
            with self.subTest(lines=lines):
                self._check(_diff(lines), False)

    def test_each_form_is_released_in_part_of_a_statement(self):
        body = 'first = 1\n    load(first)\n'
        call = 'result = load(\n    other,\n)\n'
        cases = [(body, 1, header) for header in HEADERS]
        cases.append(('if first:\n    pass\n    load(first)\n', 2, 'elif @:'))
        cases.extend((call, 2, f'    {form},') for form in COMPARISONS + LAMBDAS)
        for source, after, line in cases:
            value = _insert_diff(source, after, line)
            with self.subTest(line=line):
                self._check(value, False, source)
                self._check(value, True)
                self._check(value, True, source + 'broken = (\n')

    def test_a_comparison_with_a_written_value_is_refused(self):
        for value in WRITTEN:
            for lines in ([f'result = @ == {value}'], [f'result = self.@ == {value}'],
                          [f'result = {value} == @ == other'],
                          [f'if @ == {value}:', '    pass'], [f'if {value} == @:', '    pass'],
                          [f'while other or {value} == self.@:', '    pass']):
                with self.subTest(lines=lines):
                    self._check(_diff(lines), True)

    def test_a_comparison_continued_on_unchanged_lines_is_refused(self):
        # The added line alone parses; only the complete file shows the rest.
        for before, after, refused in (('', '', False), ('    "zq" ==\n', '', True),
                                       ('', '    == "zq"\n', True), ('', '    ("zq")\n', True)):
            source = 'head = (\n' + before + after + ')\nlast = 1\n'
            with self.subTest(before=before, after=after):
                self._check(_insert_diff(source, 2 if before else 1, '    @ == other'),
                            refused, source)

    def test_a_written_value_in_the_body_is_refused(self):
        for header in ('if @:', 'while @:', 'for item in @:', 'with @:'):
            for body in ('@ = "zq"', '"zq"'):
                for lines in ([f'{header} {body}'], [header, f'    {body}']):
                    with self.subTest(lines=lines):
                        self._check(_diff(lines), True)
        self._check(_diff(['with load("zq") as @:', '    pass']), True)

    def test_a_first_assignment_of_a_written_value_is_refused(self):
        cases = [('if @:', form.format(value)) for form in ASSIGNMENTS for value in WRITTEN]
        cases.extend((header, 'other = 7') for header in HEADERS)
        cases.extend([('if @:', 'other = [first, {first: -7}]'), ('if @:', 'other = f"{first}"')])
        for header, body in cases:
            for lines in ([f'{header} {body}'], [header, f'    {body}']):
                with self.subTest(lines=lines):
                    self._check(_diff(lines), True)
        self._check(_diff(['if other:', '    pass', 'elif @:', '    other = 7']), True)
        # The assignment may also stand on an unchanged line after the header.
        for value, refused in (('7', True), ('first', False)):
            source = f'last = 1\n    other = {value}\n'
            with self.subTest(value=value):
                self._check(_insert_diff(source, 1, 'if @:'), refused, source)

    def test_a_first_statement_without_a_written_value_is_released(self):
        for body in ('other["zq"] = first', 'other["zq"], first = load(first)',
                     'other = None', "other = ''", "other = load(first, '')", 'other: load',
                     'load("zq")'):
            for lines in ([f'if @: {body}'], ['if @:', f'    {body}']):
                with self.subTest(lines=lines):
                    self._check(_diff(lines), False)
        self._check(_diff(['def run(other):', '    if @:', '        return "zq"']), False)

    def test_a_lambda_called_on_the_spot_is_refused(self):
        for form in ('(lambda @: other)("zq")', '(lambda @: other)(first)',
                     '(lambda first, @: other)(first, 7)', '(first or (lambda @: other))("zq")',
                     'load((lambda @: other)("zq"))'):
            with self.subTest(form=form):
                self._check(_diff([f'result = {form}']), True)
        for form in ('load(lambda @: other)', 'load(first, key=lambda @: other)',
                     'load(lambda @: other)("zq")'):
            with self.subTest(form=form):
                self._check(_diff([f'result = {form}']), False)

    def test_a_lambda_with_a_written_value_is_refused(self):
        for value in WRITTEN:
            with self.subTest(value=value):
                self._check(_diff([f'result = lambda @: {value}']), True)
        self._check(_diff(['result = lambda @="zq": other']), True)

    def test_other_places_are_refused(self):
        for form in ('if @: pass', 'result = @ == other', 'result = lambda @: other'):
            self._check(_diff([form]), False)
            for lines in ([f'# {form}'], [f"note = '{form}'"], ['note = """', form, '"""'],
                          [form, f'# {form}']):
                with self.subTest(lines=lines):
                    self._check(_diff(lines), True)
            self._check(_diff([form], 'pkg/mod.js'), True, path='pkg/mod.js')
        self._check(_diff(['note = f"{@ == other}"']), True)

    def test_unknown_earlier_lines_or_parser_failure_is_refused(self):
        source = 'x = 1\nx = 2\nx = 3\n'
        for form in ('if @: pass', 'result = @ == other', 'result = lambda @: other'):
            value = _insert_diff(source, 2, form)
            with self.subTest(form=form):
                self._check(value, False, source)
                self._check(value, True)
                self._check(_diff([form, 'broken = (']), True)
                with mock.patch.object(developer_diff_screen.ast, 'parse',
                                       side_effect=RecursionError):
                    self._check(value, True, source)


if __name__ == '__main__':
    unittest.main()
