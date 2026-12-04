"""Developer diff screen: two Python shapes released by syntax, none by value (#3482).

Shapes one (an assignment from a call or subscript) and two (an f-string) release
only when every string literal in the value is empty or exactly one character.
Each released row has a refusing twin with a two-character literal and a refusing
twin with a longer hardcoded value. A keyword match in a non-Python file refuses
as on main. Keywords and values are assembled at run time, and every
shared-pattern string (private key, cloud key, JWT, ...) lives in the labelled
helpers of test_developer_diff_screen. No row here is a credential.
"""

import inspect
import sys
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import developer_diff_screen, test_output_excerpts
from llmtool.developer_diff_screen import developer_diff_sensitive
from llmtool.task_submission_cli import (
    _added_diff_content, _patch_paths, _strict_developer_output_rejection)
from llmtool.test_output_excerpts import _emitted_sensitive

CODE = 'DEVELOPER_OUTPUT_SENSITIVE'
PY = 'pkg/mod.py'

KW = 'to' + 'ken'
PW = 'pass' + 'word'
SC = 'sec' + 'ret'
API = 'api' + '_key'
VALUE = 'zq' + 'xv' * 6

Case = namedtuple('Case', 'name path lines refused')


def _cases():
    return (
        # Shape 1: an assignment from a call or subscript; literals of at most one character.
        Case('subscript name', PY, [f'{KW} = values[other]'], False),
        Case('subscript slice', PY, [f'{KW} = values[1:other]'], False),
        Case('subscript one character', PY, [f'{KW} = values["k"]'], False),
        Case('subscript empty string', PY, [f'{KW} = values[""]'], False),
        Case('subscript chained', PY, [f'{SC} = self.cache["a"][other]'], False),
        Case('call empty default', PY, [f'{PW} = config.get(name, "")'], False),
        Case('call separator', PY, [f'{API} = load_value(other, "/")'], False),
        Case('call number', PY, [f'{KW} = load_value(other, 3)'], False),
        Case('keyword argument subscript', PY, [f'call({KW}=cfg["a"])'], False),
        Case('parameter default subscript', PY, [f'def run({KW}=cfg["a"]):', '    pass'], False),
        Case('annotated subscript', PY, [f'{KW}: str = cfg["a"]'], False),
        # Refusing twins of shape 1: a two-character literal.
        Case('subscript two characters', PY, [f'{KW} = values["ab"]'], True),
        Case('subscript two separators', PY, [f'{KW} = values["__"]'], True),
        Case('subscript two spaces', PY, [f'{KW} = values["  "]'], True),
        Case('call two characters', PY, [f'{PW} = config.get(name, "ab")'], True),
        Case('keyword argument two characters', PY, [f'call({KW}=cfg["ab"])'], True),
        Case('parameter default two characters', PY, [f'def run({KW}=cfg["ab"]):', '    pass'], True),
        Case('annotated two characters', PY, [f'{KW}: str = cfg["ab"]'], True),
        Case('one character beside two', PY, [f'{KW} = load("a", "ab")'], True),
        # Refusing twins of shape 1: a longer hardcoded value, and text that looked like a name.
        Case('subscript with value', PY, [f'{KW} = values["{VALUE}"]'], True),
        Case('subscript lookup name', PY, [f'{KW} = os.environ["MY_KEY"]'], True),
        Case('subscript word chain', PY, [f'{KW} = values["a_b"]'], True),
        Case('subscript digits', PY, [f'{KW} = values["abc123"]'], True),
        Case('subscript one word', PY, [f'{KW} = values["name"]'], True),
        Case('subscript bytes', PY, [f'{KW} = values[b"a"]'], True),
        Case('subscript slice value', PY, [f'{KW} = values[other:"{VALUE}"]'], True),
        Case('call with value', PY, [f'{KW} = load("a", "{VALUE}")'], True),
        Case('call keyword value', PY, [f'{KW} = load(name="{VALUE}")'], True),
        Case('nested call value', PY, [f'{KW} = a.b(c["x"], d(["{VALUE}"]))'], True),
        Case('keyword argument value', PY, [f'call({KW}=cfg["{VALUE}"])'], True),
        Case('parameter default value', PY, [f'def run({KW}=cfg["{VALUE}"]):', '    pass'], True),
        Case('plain string stays refused', PY, [f'{KW} = "a"'], True),
        Case('subscript in tuple', PY, [f'{KW} = values[other],'], True),
        # Shape 2: an f-string whose literal parts are at most one character.
        Case('f-string names', PY, [f'{KW} = f"{{prefix}}_{{name}}"'], False),
        Case('f-string attribute and call', PY, [f'{KW} = f"{{self.prefix}}.{{load(a)}}"'], False),
        Case('f-string separator', PY, [f'{KW} = f"{{a}}/{{b}}"'], False),
        Case('f-string conversion', PY, [f'{KW} = f"{{name!r}}"'], False),
        Case('f-string call one character', PY, [f'''{SC} = f"{{load('a')}}"'''], False),
        Case('f-string only a name', PY, [f'{PW} = f"{{name}}"'], False),
        Case('f-string in a call argument', PY, [f'call({API}=f"{{a}}_{{b}}")'], False),
        # Refusing twins of shape 2: a two-character literal part.
        Case('f-string two characters', PY, [f'{KW} = f"{{a}}__{{b}}"'], True),
        Case('f-string two characters after', PY, [f'{KW} = f"{{name}}ab"'], True),
        Case('f-string two characters before', PY, [f'{KW} = f"ab{{name}}"'], True),
        Case('f-string call two characters', PY, [f'''{SC} = f"{{load('ab')}}"'''], True),
        Case('f-string in a call argument two characters', PY, [f'call({API}=f"{{a}}__{{b}}")'], True),
        # Refusing twins of shape 2: a longer hardcoded value.
        Case('f-string value before', PY, [f'{KW} = f"{VALUE}{{name}}"'], True),
        Case('f-string value after', PY, [f'{KW} = f"{{name}}{VALUE}"'], True),
        Case('f-string one word', PY, [f'{KW} = f"prefix{{name}}"'], True),
        Case('f-string digits', PY, [f'{KW} = f"{{name}}_9"'], True),
        Case('f-string only a value', PY, [f'{KW} = f"{VALUE}"'], True),
        Case('f-string call with value', PY, [f'''{KW} = f"{{load('{VALUE}')}}"'''], True),
        Case('f-string format spec', PY, [f'{KW} = f"{{name:>8}}"'], True),
        Case('f-string operator part', PY, [f'{KW} = f"{{name + other}}"'], True),
        Case('f-string subscript part', PY, [f'{KW} = f"{{values[0]}}"'], True),
        Case('f-string debug form', PY, [f'{KW} = f"{{name=}}"'], True),
        Case('f-string value in a call argument', PY, [f'call({API}=f"{VALUE}{{b}}")'], True),
    )


def _diff(path, lines):
    return (f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n'
            f'@@ -1 +1,{len(lines)} @@\n-previous_line\n'
            + ''.join('+' + line + '\n' for line in lines))


class ShapeTableTests(unittest.TestCase):
    def test_table(self):
        for case in _cases():
            with self.subTest(case.name):
                rejection = _strict_developer_output_rejection(
                    _diff(case.path, case.lines), [case.path])
                self.assertEqual(rejection, CODE if case.refused else None)

    def test_every_row_is_a_shared_screen_match(self):
        for case in _cases():
            with self.subTest(case.name):
                self.assertTrue(_emitted_sensitive('\n'.join(case.lines)))
                self.assertTrue(_emitted_sensitive(_added_diff_content(
                    _diff(case.path, case.lines))))

    def test_every_kept_shape_has_both_refusing_twins(self):
        names = {case.name: case.refused for case in _cases()}
        for released, short_twin, long_twin in (
                ('subscript name', 'subscript two characters', 'subscript with value'),
                ('f-string names', 'f-string two characters', 'f-string value before')):
            self.assertIs(names[released], False)
            self.assertIs(names[short_twin], True)
            self.assertIs(names[long_twin], True)

    def test_shared_screen_result_is_unchanged(self):
        self.assertIs(developer_diff_screen._SENSITIVE, test_output_excerpts._SENSITIVE)
        self.assertIs(developer_diff_screen._emitted_sensitive, _emitted_sensitive)
        for case in _cases():
            text = '\n'.join(case.lines)
            with self.subTest(case.name):
                before = _emitted_sensitive(text)
                _strict_developer_output_rejection(_diff(case.path, case.lines), [case.path])
                self.assertEqual(_emitted_sensitive(text), before)
                self.assertTrue(before)


class RuleTests(unittest.TestCase):
    def test_texts_of_at_most_one_character_pass(self):
        for text in ('', 'a', 'Z', '_', '/', ' ', '.', 'é'):
            with self.subTest(text=text):
                self.assertTrue(developer_diff_screen._short_literal(text))

    def test_longer_and_non_text_values_fail(self):
        for text in ('ab', 'a_b', 'name', 'MY_KEY', 'db.name', '__', '  ', '\r\n', 'a_b_c_d_e',
                     'abc123', VALUE, b'', b'a', None, 7):
            with self.subTest(text=text):
                self.assertFalse(developer_diff_screen._short_literal(text))

    def test_the_bound_is_not_configurable(self):
        self.assertEqual(list(inspect.signature(developer_diff_sensitive).parameters),
                         ['value', 'added', 'patch_paths', 'sources'])
        self.assertEqual(list(inspect.signature(
            developer_diff_screen._short_literal).parameters), ['text'])

    def test_the_prose_and_name_rules_are_gone(self):
        for name in ('_label_released', '_span_released', '_cannot_hold_credential',
                     '_NAME_CHAIN', '_SEPARATORS', '_PROSE_SUFFIXES', '_LABEL_TAIL', '_CODE_SPAN'):
            with self.subTest(name=name):
                self.assertFalse(hasattr(developer_diff_screen, name))


class NonPythonTargetTests(unittest.TestCase):
    """A keyword match in a non-Python file refuses, whatever its shape (as on main)."""

    LINES = ([f'{KW}:'], [f'{PW} :'], [f'`{KW}=other_name`'], [f'{KW}=other_name'],
             [f'{KW} = values[other]'], [f'{KW} = f"{{a}}_{{b}}"'], [f'{KW}: {VALUE}'])
    PATHS = ('docs/notes.md', 'docs/notes.markdown', 'docs/notes.rst', 'docs/notes.txt',
             'conf/app.json', 'deploy/app.yaml', 'bin/run.sh', 'conf/app.ini',
             'out/run.log', 'Makefile', 'pkg/mod.PY', 'pkg/mod.pyi', 'docs/notes.md.bak',
             'docs/notes.MD', 'docs/notes.rst.txt.sh')

    def test_other_file_types_get_exactly_the_shared_result(self):
        for path in self.PATHS:
            for lines in self.LINES:
                value = _diff(path, lines)
                added = _added_diff_content(value)
                with self.subTest(path=path, lines=lines):
                    self.assertTrue(_emitted_sensitive(added))
                    self.assertEqual(developer_diff_sensitive(value, added, _patch_paths), True)
                    self.assertEqual(_strict_developer_output_rejection(value, [path]), CODE)

    def test_prose_lines_refuse_in_python_files(self):
        for line in (f'{KW}:', f'`{KW}=other_name`'):
            with self.subTest(line=line):
                self.assertEqual(_strict_developer_output_rejection(_diff(PY, [line]), [PY]), CODE)


class FailClosedTests(unittest.TestCase):
    ROWS = (f'{KW} = values["k"]', f'{KW} = f"{{a}}_{{b}}"')

    def test_malformed_diff_keeps_shared_result(self):
        for line in self.ROWS:
            value = _diff(PY, [line]).replace('@@ -1 +1,1 @@', '@@ -1 +1,3 @@')
            with self.subTest(line=line):
                self.assertEqual(_strict_developer_output_rejection(value, [PY]), CODE)
                self.assertIsNone(_strict_developer_output_rejection(_diff(PY, [line]), [PY]))

    def test_unparsable_block_keeps_shared_result(self):
        for line in (f'{KW} = values[other', f'{KW} = f"{{a}}_{{b}}', f'{KW} = load(f"{{a}}"'):
            with self.subTest(line=line):
                self.assertEqual(_strict_developer_output_rejection(_diff(PY, [line]), [PY]), CODE)

    def test_error_keeps_shared_result(self):
        for line in self.ROWS:
            value = _diff(PY, [line])
            added = _added_diff_content(value)
            with self.subTest(line=line):
                self.assertFalse(developer_diff_sensitive(value, added, _patch_paths))

                def broken(text):
                    raise RuntimeError('unexpected')
                self.assertTrue(developer_diff_sensitive(value, added, broken))
                with mock.patch.object(developer_diff_screen, '_layout', side_effect=RuntimeError):
                    self.assertTrue(developer_diff_sensitive(value, added, _patch_paths))

    def test_error_inside_a_shape_check_keeps_shared_result(self):
        checks = (
            (f'{KW} = values["k"]', '_safe_value'),
            (f'{KW} = values["k"]', '_short_literal'),
            (f'{KW} = f"{{a}}_{{b}}"', '_safe_value'),
            (f'{KW} = f"{{a}}_{{b}}"', '_short_literal'),
        )
        for line, name in checks:
            value = _diff(PY, [line])
            added = _added_diff_content(value)
            with self.subTest(line=line, check=name):
                self.assertFalse(developer_diff_sensitive(value, added, _patch_paths))
                with mock.patch.object(developer_diff_screen, name, side_effect=RuntimeError):
                    self.assertTrue(developer_diff_sensitive(value, added, _patch_paths))

    def test_added_text_must_match_the_shared_input(self):
        for line in self.ROWS:
            value = _diff(PY, [line])
            with self.subTest(line=line):
                self.assertTrue(developer_diff_sensitive(
                    value, _added_diff_content(value) + '\nx = 1', _patch_paths))

    def test_ast_error_keeps_shared_result(self):
        value = _diff(PY, [f'{KW} = values[other]'])
        with mock.patch.object(developer_diff_screen.ast, 'parse', side_effect=RecursionError):
            self.assertTrue(developer_diff_sensitive(
                value, _added_diff_content(value), _patch_paths))


def _insert_diff(source, at, added, path=PY):
    old = source.split('\n')[:-1]
    before, after = old[max(0, at - 3):at], old[at:at + 3]
    start = at - len(before) + 1
    context = len(before) + len(after)
    return (f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n'
            f'@@ -{start},{context} +{start},{context + len(added)} @@\n'
            + ''.join(' ' + line + '\n' for line in before)
            + ''.join('+' + line + '\n' for line in added)
            + ''.join(' ' + line + '\n' for line in after))


class EarlierStringTests(unittest.TestCase):
    """The kept Python shapes keep the proof that no earlier string covers the block."""

    LINES = (f'{KW} = values[other]', f'{KW} = f"{{a}}_{{b}}"')

    def test_unknown_unchanged_lines_keep_the_refusal(self):
        for line in self.LINES:
            value = (f'diff --git a/{PY} b/{PY}\n--- a/{PY}\n+++ b/{PY}\n@@ -5,2 +5,3 @@\n'
                     f' same\n+{line}\n same\n')
            with self.subTest(line=line):
                self.assertEqual(_strict_developer_output_rejection(value, [PY]), CODE)

    def test_keyword_inside_an_open_string_is_refused(self):
        closed = 'import os\n\nfirst = 1\nsecond = 2\nthird = 3\nfourth = 4\n'
        opened = 'NOTE = """\nbody one\nbody two\nbody three\nbody four\n"""\n'
        for line in self.LINES:
            with self.subTest(line=line):
                self.assertIsNone(_strict_developer_output_rejection(
                    _insert_diff(closed, 3, [line]), [PY], sources=lambda path: closed))
                self.assertEqual(_strict_developer_output_rejection(
                    _insert_diff(opened, 3, [line]), [PY], sources=lambda path: opened), CODE)

    def test_missing_source_keeps_the_refusal(self):
        closed = 'import os\n\nfirst = 1\nsecond = 2\nthird = 3\nfourth = 4\n'

        def missing(path):
            raise KeyError(path)
        for line in self.LINES:
            with self.subTest(line=line):
                self.assertEqual(_strict_developer_output_rejection(
                    _insert_diff(closed, 3, [line]), [PY], sources=missing), CODE)


class MixedBlockTests(unittest.TestCase):
    def test_a_release_removes_only_its_own_match(self):
        for first, second in ((f'{KW} = values[other]', f'{PW} = values["{VALUE}"]'),
                              (f'{KW} = values[other]', f'{PW} = values["ab"]'),
                              (f'{KW} = f"{{a}}_{{b}}"', f'{PW} = f"{VALUE}{{b}}"'),
                              (f'{KW} = f"{{a}}_{{b}}"', f'{PW} = f"{{a}}__{{b}}"'),
                              (f'{KW} = values[other]', f'{PW} = "{VALUE}"')):
            with self.subTest(first=first, second=second):
                self.assertEqual(_strict_developer_output_rejection(
                    _diff(PY, [first, second]), [PY]), CODE)
                self.assertIsNone(_strict_developer_output_rejection(
                    _diff(PY, [first, f'{SC} = values[other]']), [PY]))

    def test_files_are_screened_by_their_own_type(self):
        py = _diff(PY, [f'{KW} = values[other]'])
        md = _diff('docs/notes.md', [f'{KW}:'])
        yaml = _diff('deploy/app.yaml', [f'{KW}:'])
        paths = [PY, 'docs/notes.md', 'deploy/app.yaml']
        self.assertIsNone(_strict_developer_output_rejection(py, [PY]))
        for value in (py + md, py + yaml, yaml + md, md + py):
            with self.subTest(order=value[:30]):
                self.assertEqual(_strict_developer_output_rejection(value, paths), CODE)


if __name__ == '__main__':
    unittest.main()
