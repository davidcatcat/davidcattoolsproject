"""#3781: a result head that breaks a production module still gets a test run.

A Developer head whose changed production module did not parse made the pinned
search incomplete.  Task advance then stopped before the EC2 run, a manual
remote test failed closed and a manual review was refused for want of a test
receipt, so no FAIL could exist and no repair could start.  The pinned set for
such a module is now every test module that names it: those tests fail to
import it, which gives the normal test FAIL and test repair.  A base revision
that does not parse still leaves the set incomplete.

The search is pure; the fixture reader below is the only repository access.
"""

import unittest

from llmtool import pinned_tests

BASE = 'a' * 40
HEAD = 'b' * 40
MODULE = 'tools/llmtool/llmtool/beta_3781.py'
OTHER = 'tools/llmtool/llmtool/gamma_3781.py'
BROKEN = 'import re\nPATTERN = re.compile(rf"[{<]{X}")\ndef run(:\n'


class Reader:
    def __init__(self, files):
        self.files = files

    def read(self, revision, path):
        return self.files.get(revision, {}).get(path)

    def list_files(self, revision):
        return list(self.files.get(revision, {}))


def admitted(path):
    if not path.startswith('tools/llmtool/tests/') or not path.endswith('.py'):
        return None
    stem = path.rsplit('/', 1)[-1][:-3]
    return stem if stem.startswith('test_') else None


def tests_at_head():
    return {
        'tools/llmtool/tests/test_3781_imports_beta.py':
            'from llmtool.beta_3781 import run\nrun()\n',
        'tools/llmtool/tests/test_3781_module_import.py':
            'import llmtool.beta_3781 as beta\n',
        'tools/llmtool/tests/test_3781_unrelated.py':
            'from llmtool.gamma_3781 import keep\nkeep()\n',
        'tools/llmtool/tests/test_3781_beta_in_a_longer_word.py':
            'beta_3781_extra = 1\n',
        'tools/llmtool/tests/test_3781_gamma_changed.py':
            'from llmtool.gamma_3781 import changed\nchanged()\n',
    }


def search(files, changed):
    reader = Reader(files)
    return pinned_tests.pinned_test_modules(
        base=BASE, head=HEAD, list_files=reader.list_files, read=reader.read,
        test_module=admitted,
        is_test_path=lambda path: path.startswith('tools/llmtool/tests/'),
        changed_paths=changed)


class UnparsableHeadTests(unittest.TestCase):
    def test_new_module_that_does_not_parse_pins_every_test_naming_it(self):
        files = {BASE: {}, HEAD: dict(tests_at_head(), **{MODULE: BROKEN})}
        self.assertEqual(search(files, [MODULE]), (
            ('test_3781_imports_beta', 'test_3781_module_import'), None))

    def test_changed_module_that_no_longer_parses_pins_every_test_naming_it(self):
        files = {BASE: {MODULE: 'def run():\n    return 1\n'},
                 HEAD: dict(tests_at_head(), **{MODULE: BROKEN})}
        self.assertEqual(search(files, [MODULE]), (
            ('test_3781_imports_beta', 'test_3781_module_import'), None))

    def test_a_broken_module_and_a_changed_definition_are_both_searched(self):
        files = {
            BASE: {MODULE: 'def run():\n    return 1\n',
                   OTHER: 'def keep():\n    return 1\n'
                          'def changed():\n    return 1\n'},
            HEAD: dict(tests_at_head(), **{
                MODULE: BROKEN,
                OTHER: 'def keep():\n    return 1\n'
                       'def changed():\n    return 2\n'}),
        }
        self.assertEqual(search(files, [MODULE, OTHER]), (
            ('test_3781_gamma_changed', 'test_3781_imports_beta',
             'test_3781_module_import'), None))

    def test_a_test_that_names_the_module_is_pinned_even_if_it_does_not_parse(self):
        head = dict(tests_at_head(), **{MODULE: BROKEN})
        head['tools/llmtool/tests/test_3781_broken_test.py'] = (
            'from llmtool.beta_3781 import run\ndef bad(:\n')
        files = {BASE: {}, HEAD: head}
        modules, code = search(files, [MODULE])
        self.assertIsNone(code)
        self.assertIn('test_3781_broken_test', modules)

    def test_no_test_names_the_broken_module_gives_the_complete_empty_set(self):
        files = {BASE: {}, HEAD: {
            MODULE: BROKEN,
            'tools/llmtool/tests/test_3781_unrelated.py': 'VALUE = 1\n'}}
        self.assertEqual(search(files, [MODULE]), ((), None))

    def test_a_base_that_does_not_parse_is_still_incomplete(self):
        files = {BASE: {MODULE: 'def run(:\n'},
                 HEAD: dict(tests_at_head(), **{MODULE: BROKEN})}
        self.assertEqual(search(files, [MODULE]),
                         (None, pinned_tests.INCOMPLETE))

    def test_the_fixture_module_really_does_not_parse(self):
        import ast
        with self.assertRaises(SyntaxError):
            ast.parse(BROKEN)


if __name__ == '__main__':
    unittest.main()
