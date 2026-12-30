"""#5182: a quoted dictionary key whose value comes from a variable.

The Developer diff screen lets an added Python line through when syntax proves
that a sensitive-sounding name is only a plain key of a dictionary and that
the same entry holds no written value. Anything else keeps the shared screen's
refusal.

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
API = 'Api' + '-Key'
SOURCE = 'result = {\n    "first": other,\n}\nlast = 1\n'


def _fill(text):
    """Put the sensitive word at each ``@`` of a line template."""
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


class DictKeyTests(unittest.TestCase):
    def _check(self, value, refused, source=None, path=PY):
        # The shared screen matches every case, so a release is a real one.
        self.assertTrue(_emitted_sensitive(_added_diff_content(value)))
        self.assertEqual(_strict_developer_output_rejection(
            value, [path], sources=None if source is None else (lambda _path: source)),
            CODE if refused else None)

    def test_a_plain_key_is_released(self):
        for key in ('"@"', "'@'", f'"X-{API}"', '"x-access-@"', "'x-@-secret'", '"@" '):
            for value in ('other', 'self.other', 'load(other, flag=first)', 'None', "''"):
                with self.subTest(key=key, value=value):
                    self._check(_diff([f'head = {{{key}: {value}}}']), False)
        # Between two hyphens the word is no match of the shared screen at all.
        self.assertIsNone(_strict_developer_output_rejection(
            _diff(['head = {"x-@-id": other}']), [PY]))

    def test_the_dictionary_may_stand_in_any_expression(self):
        for lines in (['head = {"@": other} if other else {}'],
                      ['head = {} if other else {"@": other}'],
                      ['send(first, headers={"A": first, "@": other})'],
                      ['def run(other):', '    return [{"a": {"@": other}}]'],
                      ['head = {', '    **first,', '    "@":', '        other,', '}'],
                      ['head = {"é": first, "@": other}']):
            with self.subTest(lines=lines):
                self._check(_diff(lines), False)

    def test_the_complete_new_file_can_prove_a_key(self):
        value = _insert_diff(SOURCE, 2, '    "@": other,')
        self._check(value, False, SOURCE)
        self._check(value, True)
        self._check(value, True, SOURCE.replace('other', 'first'))
        self._check(value, True, SOURCE + 'broken = (\n')
        with mock.patch.object(developer_diff_screen.ast, 'parse', side_effect=RecursionError):
            self._check(value, True, SOURCE)
        # The value of the added key may stand on an unchanged line.
        for written, refused in (('first', False), ('"zq"', True)):
            source = f'result = {{\n\n    {written},\n}}\n'
            with self.subTest(written=written):
                self._check(_insert_diff(source, 2, '    "@":'), refused, source)

    def test_a_written_value_is_refused(self):
        for written in ('"zq"', 'b"zq"', '7'):
            for form in ('{}', 'load({})', 'load(first, key=[{}])', 'load({}).other',
                         '{} if other else first', 'first if other else {}',
                         'first + {}', '{} + first', 'other or {}', 'first[{}]', '({}, first)'):
                value = form.format(written)
                with self.subTest(value=value):
                    self._check(_diff([f'head = {{"@": {value}}}']), True)
                    self._check(_insert_diff(SOURCE, 2, f'    "@": {value},'), True, SOURCE)
        self._check(_diff(['head = {"@": f"{other}"}']), True)

    def test_each_entry_is_judged_on_its_own(self):
        self._check(_diff(['head = {"@": other, "x-@": first}']), False)
        self._check(_diff(['head = {"@": other, "first": "zq"}']), False)
        for entries in ('"@": other, "x-@": "zq"', '"x-@": "zq", "@": other',
                        '"@": other, "@": "zq"', '"@": {"@": other}'):
            with self.subTest(entries=entries):
                self._check(_diff([f'head = {{{entries}}}']), True)

    def test_another_key_is_refused(self):
        for key in ('"x.@"', '"x @"', '"x1-@"', '"é-@"', '"\\N{HYPHEN-MINUS}@"', '"x" "-@"',
                    '"x-" + "@"', 'f"@"', 'f"{first}-@"', 'b"@"', 'r"@"'):
            with self.subTest(key=key):
                self._check(_diff([f'head = {{{key}: other}}']), True)

    def test_other_places_are_refused(self):
        form = 'head = {"@": other}'
        self._check(_diff([form]), False)
        for lines in ([f'# {form}'], [f"note = '{form}'"], ["note = '''", form, "'''"],
                      [form, f'# {form}'], ['note = f"""{ {"@": other} }"""'],
                      ['head = first["@":other]']):
            with self.subTest(lines=lines):
                self._check(_diff(lines), True)
        for path in ('pkg/mod.js', 'conf/app.json'):
            self._check(_diff([form], path), True, path=path)
        # The text was opened on an unchanged line before the added one.
        source = "note = '''\nx\ny\n'''\n"
        self._check(_insert_diff(source, 2, form), True, source)


if __name__ == '__main__':
    unittest.main()
