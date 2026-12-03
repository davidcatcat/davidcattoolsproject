"""#3379: main_incident_graph.parse follows its documented contract."""

from __future__ import annotations

import ast
import sys
import unittest
from unittest import mock

from llmtool import main_incident_graph as graph


class ParseTests(unittest.TestCase):
    def test_valid_source_returns_the_parsed_module(self):
        module = graph.parse('VALUE = 1\n')
        self.assertIsInstance(module, ast.Module)
        self.assertEqual(len(module.body), 1)
        self.assertIsInstance(module.body[0], ast.Assign)

    def test_non_str_input_returns_none(self):
        for text in (None, b'VALUE = 1\n', 3, ['VALUE = 1\n'], object()):
            with self.subTest(text=text):
                self.assertIsNone(graph.parse(text))

    def test_unparsable_source_returns_none(self):
        for text in ('def broken(:\n', 'VALUE =\n', '  indented = 1\n'):
            with self.subTest(text=text):
                self.assertIsNone(graph.parse(text))

    def test_source_with_a_nul_character_returns_none(self):
        for text in ('VALUE = 1\x00\n', '\x00', 'print("a\x00b")\n'):
            with self.subTest(text=repr(text)):
                self.assertIsNone(graph.parse(text))

    def test_nesting_deep_enough_to_exceed_recursion_returns_none(self):
        # Deep nesting is not parseable and must give None. This bounded input
        # is rejected by the tokenizer before the parser can exhaust memory;
        # a source large enough for the parser's own stack guard raises
        # MemoryError on Python 3.14, which the contract does not cover.
        text = '(' * 1000 + '1' + ')' * 1000
        self.assertIsNone(graph.parse(text))

    def test_recursion_error_from_the_parser_returns_none(self):
        old_limit = sys.getrecursionlimit()
        text = '1 if 1 else ' * 1000 + '1'
        try:
            sys.setrecursionlimit(200)
            with mock.patch.object(
                    graph.ast, 'parse',
                    side_effect=RecursionError('parser recursion limit')):
                result = graph.parse(text)
        finally:
            sys.setrecursionlimit(old_limit)
        self.assertIsNone(result)
        self.assertEqual(sys.getrecursionlimit(), old_limit)

    def test_path_argument_does_not_change_the_parsed_result(self):
        text = 'VALUE = 1\n'
        default = graph.parse(text)
        explicit = graph.parse(text, 'llmtool/example.py')
        self.assertEqual(ast.dump(default), ast.dump(explicit))
        self.assertEqual(ast.dump(graph.parse(text, '<supplied>')), ast.dump(explicit))

    def test_text_and_path_do_not_change_invalid_results(self):
        before = 'def broken(:\n'
        for path in ('<supplied>', 'llmtool/example.py', ''):
            with self.subTest(path=path):
                self.assertIsNone(graph.parse(before, path))
                self.assertIsNone(graph.parse('VALUE = 1\x00', path))
        self.assertEqual(before, 'def broken(:\n')


if __name__ == '__main__':
    unittest.main()
