"""Developer diff screen: four keyword shapes released by syntax, none by value (#3482).

Each shape has released rows and, beside them, the same shape carrying a
hardcoded value, which still refuses. Keywords and values are assembled at run
time, and every shared-pattern string (private key, cloud key, JWT, ...) lives in
the labelled helpers of test_developer_diff_screen. No row here is a credential.
"""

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
MD = 'docs/notes.md'

KW = 'to' + 'ken'
PW = 'pass' + 'word'
SC = 'sec' + 'ret'
API = 'api' + '_key'
VALUE = 'zq' + 'xv' * 6
LONG_WORD = 'a_' + 'b' * 13

Case = namedtuple('Case', 'name path lines refused')


def _cases():
    return (
        # Shape 1: an assignment from a call or subscript.
        Case('subscript name', PY, [f'{KW} = values[other]'], False),
        Case('subscript slice', PY, [f'{KW} = values[1:other]'], False),
        Case('subscript lookup name', PY, [f'{KW} = os.environ["MY_KEY"]'], False),
        Case('subscript chained', PY, [f'{SC} = self.cache["a_b"][other]'], False),
        Case('call lookup name', PY, [f'{PW} = config.get("db.name", "")'], False),
        Case('call separator', PY, [f'{API} = load_value(other, "/")'], False),
        Case('keyword argument subscript', PY, [f'call({KW}=cfg["a_b"])'], False),
        Case('parameter default subscript', PY, [f'def run({KW}=cfg["a_b"]):', '    pass'], False),
        Case('annotated subscript', PY, [f'{KW}: str = cfg["a_b"]'], False),
        Case('subscript with value', PY, [f'{KW} = values["{VALUE}"]'], True),
        Case('subscript digits', PY, [f'{KW} = values["abc123"]'], True),
        Case('subscript one word', PY, [f'{KW} = values["name"]'], True),
        Case('subscript five words', PY, [f'{KW} = values["a_b_c_d_e"]'], True),
        Case('subscript long word', PY, [f'{KW} = values["{LONG_WORD}"]'], True),
        Case('subscript with space', PY, [f'{KW} = values["a_b c_d"]'], True),
        Case('subscript with hyphen word', PY, [f'{KW} = values["a-b"]'], True),
        Case('subscript bytes', PY, [f'{KW} = values[b"a_b"]'], True),
        Case('subscript slice value', PY, [f'{KW} = values[other:"{VALUE}"]'], True),
        Case('call with value', PY, [f'{KW} = load("a_b", "{VALUE}")'], True),
        Case('call keyword value', PY, [f'{KW} = load(name="{VALUE}")'], True),
        Case('nested call value', PY, [f'{KW} = a.b(c["x_y"], d(["{VALUE}"]))'], True),
        Case('keyword argument value', PY, [f'call({KW}=cfg["{VALUE}"])'], True),
        Case('parameter default value', PY, [f'def run({KW}=cfg["{VALUE}"]):', '    pass'], True),
        Case('plain string stays refused', PY, [f'{KW} = "a_b"'], True),
        Case('subscript in tuple', PY, [f'{KW} = values[other],'], True),
        # Shape 2: an f-string of safe literal parts and names, attributes, calls.
        Case('f-string names', PY, [f'{KW} = f"{{prefix}}_{{name}}"'], False),
        Case('f-string attribute and call', PY, [f'{KW} = f"{{self.prefix}}.{{load(a)}}"'], False),
        Case('f-string separator', PY, [f'{KW} = f"{{a}}/{{b}}"'], False),
        Case('f-string conversion', PY, [f'{KW} = f"{{name!r}}"'], False),
        Case('f-string call lookup name', PY, [f'''{SC} = f"{{load('a_b')}}"'''], False),
        Case('f-string only a name', PY, [f'{PW} = f"{{name}}"'], False),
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
        Case('f-string in a call argument', PY, [f'call({API}=f"{{a}}_{{b}}")'], False),
        Case('f-string value in a call argument', PY, [f'call({API}=f"{VALUE}{{b}}")'], True),
        # Shape 3: the keyword as a label, nothing after it on the line.
        Case('label', MD, [f'{KW}:'], False),
        Case('label upper case', MD, [f'{KW.upper()}:'], False),
        Case('label with words before', MD, [f'Access {KW}:'], False),
        Case('label in a list', MD, [f'- {SC}:  '], False),
        Case('label with blank before colon', MD, [f'{PW} :'], False),
        Case('label in text file', 'docs/notes.txt', [f'{API}:'], False),
        Case('label in rst file', 'docs/notes.rst', [f'{KW}:'], False),
        Case('label in markdown file', 'docs/notes.markdown', [f'{KW}:'], False),
        Case('label with value', MD, [f'{KW}: {VALUE}'], True),
        Case('label with tight value', MD, [f'{KW}:{VALUE}'], True),
        Case('label with quoted value', MD, [f'{KW}: "{VALUE}"'], True),
        Case('label with tab value', MD, [f'{KW}:\t{VALUE}'], True),
        Case('label with comment', MD, [f'{KW}: # note'], True),
        Case('label with equals sign', MD, [f'{KW}='], True),
        Case('label in bold', MD, [f'**{KW}:**'], True),
        Case('quoted label', MD, [f'"{KW}":'], True),
        Case('second label has a value', MD, [f'{KW}: {PW}:'], True),
        Case('label then value on its own line', MD, [f'{KW}: {VALUE}', f'{PW}:'], True),
        # Shape 4: keyword, equals sign and one bare name as one code span.
        Case('span', MD, [f'`{KW}=other_name`'], False),
        Case('span with blanks', MD, [f'`{KW} = self.other`'], False),
        Case('span inside text', MD, [f'See `{SC}=a.b_c` for details'], False),
        Case('span with blank before name', MD, [f'`{PW}= load_it`'], False),
        Case('span in text file', 'docs/notes.txt', [f'`{API}=my_key`'], False),
        Case('span with value', MD, [f'`{KW}={VALUE}`'], True),
        Case('span with digits', MD, [f'`{KW}=abc123`'], True),
        Case('span with quoted value', MD, [f'`{KW}="{VALUE}"`'], True),
        Case('span with colon', MD, [f'`{KW}: other_name`'], True),
        Case('span with call', MD, [f'`{KW}=other_name()`'], True),
        Case('span with hyphen name', MD, [f'`{KW}=other-name`'], True),
        Case('span with extra word', MD, [f'`{KW}=other_name extra`'], True),
        Case('span with text before keyword', MD, [f'`x {KW}=other_name`'], True),
        Case('span unterminated', MD, [f'`{KW}=other_name'], True),
        Case('span doubled', MD, [f'``{KW}=other_name``'], True),
        Case('span closed twice', MD, [f'`{KW}=other_name``'], True),
        Case('no span', MD, [f'{KW}=other_name'], True),
        Case('span beside a value', MD, [f'`{KW}=other_name` and {PW}={VALUE}'], True),
        Case('span beside a second span with value', MD,
             [f'`{KW}=other_name` `{PW}={VALUE}`'], True),
        Case('span across lines', MD, [f'`{KW}=', 'other_name`'], True),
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

    def test_every_shape_has_a_released_and_a_refused_row(self):
        names = {case.name: case.refused for case in _cases()}
        for released, refused in (('subscript name', 'subscript with value'),
                                  ('f-string names', 'f-string value before'),
                                  ('label', 'label with value'),
                                  ('span', 'span with value')):
            self.assertIs(names[released], False)
            self.assertIs(names[refused], True)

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
    def test_texts_that_cannot_hold_a_credential(self):
        for text in ('', 'a_b', 'MY_KEY', 'db.name', 'a.b.c.d', 'Ab_Cd', '_', '::', '/',
                     ' - ', '_' * 8, 'a' * 12 + '_' + 'b' * 12):
            with self.subTest(text=text):
                self.assertTrue(developer_diff_screen._cannot_hold_credential(text))

    def test_texts_that_can(self):
        for text in ('name', 'a_b_c_d_e', 'abc123', 'a_1', 'a-b', 'a b', 'a_', '_a', 'a__b',
                     LONG_WORD, '_' * 9, 'é_b', 'a_b\n', 'a_b ', VALUE, b'a_b', None, 7):
            with self.subTest(text=text):
                self.assertFalse(developer_diff_screen._cannot_hold_credential(text))


class NonProseTargetTests(unittest.TestCase):
    def test_other_file_types_get_exactly_the_shared_result(self):
        lines_list = [[f'{KW}:'], [f'{PW} :'], [f'`{KW}=other_name`'], [f'{KW}=other_name']]
        for path in ('conf/app.json', 'deploy/app.yaml', 'bin/run.sh', 'conf/app.ini',
                     'out/run.log', 'Makefile', 'pkg/mod.PY', 'pkg/mod.pyi', 'docs/notes.md.bak',
                     'docs/notes.MD', 'docs/notes.rst.txt.sh'):
            for lines in lines_list:
                value = _diff(path, lines)
                added = _added_diff_content(value)
                with self.subTest(path=path, lines=lines):
                    self.assertTrue(_emitted_sensitive(added))
                    self.assertEqual(developer_diff_sensitive(value, added, _patch_paths), True)

    def test_prose_shapes_do_not_apply_to_python_files(self):
        for line in (f'{KW}:', f'`{KW}=other_name`'):
            with self.subTest(line=line):
                self.assertEqual(_strict_developer_output_rejection(_diff(PY, [line]), [PY]), CODE)

    def test_python_shapes_do_not_apply_to_prose_files(self):
        for line in (f'{KW} = values[other]', f'{KW} = f"{{a}}_{{b}}"', f'{KW} = other'):
            with self.subTest(line=line):
                self.assertEqual(_strict_developer_output_rejection(_diff(MD, [line]), [MD]), CODE)


class FailClosedTests(unittest.TestCase):
    ROWS = ((PY, f'{KW} = values[other]'), (PY, f'{KW} = f"{{a}}_{{b}}"'),
            (MD, f'{KW}:'), (MD, f'`{KW}=other_name`'))

    def test_malformed_diff_keeps_shared_result(self):
        for path, line in self.ROWS:
            value = _diff(path, [line]).replace('@@ -1 +1,1 @@', '@@ -1 +1,3 @@')
            with self.subTest(path=path, line=line):
                self.assertEqual(_strict_developer_output_rejection(value, [path]), CODE)
                self.assertIsNone(_strict_developer_output_rejection(_diff(path, [line]), [path]))

    def test_unparsable_block_keeps_shared_result(self):
        for line in (f'{KW} = values[other', f'{KW} = f"{{a}}_{{b}}', f'{KW} = load(f"{{a}}"'):
            with self.subTest(line=line):
                self.assertEqual(_strict_developer_output_rejection(_diff(PY, [line]), [PY]), CODE)

    def test_error_keeps_shared_result(self):
        for path, line in self.ROWS:
            value = _diff(path, [line])
            added = _added_diff_content(value)
            with self.subTest(path=path, line=line):
                self.assertFalse(developer_diff_sensitive(value, added, _patch_paths))

                def broken(text):
                    raise RuntimeError('unexpected')
                self.assertTrue(developer_diff_sensitive(value, added, broken))
                with mock.patch.object(developer_diff_screen, '_layout', side_effect=RuntimeError):
                    self.assertTrue(developer_diff_sensitive(value, added, _patch_paths))

    def test_error_inside_a_shape_check_keeps_shared_result(self):
        checks = (
            (PY, f'{KW} = values[other]', '_safe_value'),
            (PY, f'{KW} = f"{{a}}_{{b}}"', '_safe_value'),
            (PY, f'{KW} = f"{{a}}_{{b}}"', '_cannot_hold_credential'),
            (MD, f'{KW}:', '_label_released'),
            (MD, f'`{KW}=other_name`', '_label_released'),
            (MD, f'`{KW}=other_name`', '_span_released'),
        )
        for path, line, name in checks:
            value = _diff(path, [line])
            added = _added_diff_content(value)
            with self.subTest(path=path, line=line, check=name):
                self.assertFalse(developer_diff_sensitive(value, added, _patch_paths))
                with mock.patch.object(developer_diff_screen, name, side_effect=RuntimeError):
                    self.assertTrue(developer_diff_sensitive(value, added, _patch_paths))

    def test_added_text_must_match_the_shared_input(self):
        for path, line in self.ROWS:
            value = _diff(path, [line])
            with self.subTest(path=path):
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
    """The new Python shapes keep the proof that no earlier string covers the block."""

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
                              (f'{KW} = f"{{a}}_{{b}}"', f'{PW} = f"{VALUE}{{b}}"'),
                              (f'{KW} = values[other]', f'{PW} = "{VALUE}"')):
            with self.subTest(first=first, second=second):
                self.assertEqual(_strict_developer_output_rejection(
                    _diff(PY, [first, second]), [PY]), CODE)
                self.assertIsNone(_strict_developer_output_rejection(
                    _diff(PY, [first, f'{SC} = values[other]']), [PY]))

    def test_files_are_screened_by_their_own_type(self):
        py = _diff(PY, [f'{KW} = values[other]'])
        md = _diff(MD, [f'{KW}:'])
        yaml = _diff('deploy/app.yaml', [f'{KW}:'])
        self.assertIsNone(_strict_developer_output_rejection(py + md, [PY, MD]))
        for value in (py + yaml, yaml + md):
            with self.subTest(order=value[:30]):
                self.assertEqual(_strict_developer_output_rejection(
                    value, [PY, MD, 'deploy/app.yaml']), CODE)


if __name__ == '__main__':
    unittest.main()
