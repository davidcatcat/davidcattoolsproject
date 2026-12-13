"""Tests for ``llmtool.gateway_command_list`` (item 4139).

Pins the contract of ``command_evidence_items``: one item per command
string in the gateway's order, each carrying the text the supplied
rule returns and the supplied end value; the supplied bound limits
how many items are kept; an absent value gives an empty list; a value
that is not a list of strings, and a bound that is not a positive
whole number or a rule that is not callable, are refused with the
module's own error and its fixed code, keeping nothing.

The limit, render rule and end value are the shared command evidence
helper's values; the tests supply them. The new module uses no other
llmtool module, so the tests import only it. No test contains any
credential-shaped string.
"""

import ast
import importlib
import sys
import unittest
from pathlib import Path

from llmtool import gateway_command_list
from llmtool.gateway_command_list import (INVALID_COMMANDS,
                                          CommandListError,
                                          command_evidence_items)


def _kept_text(command):
    """Test render rule: keeps the text (echoes it)."""
    return 'kept:' + command


def _withheld_text(command):
    """Test render rule: withholds the text (returns a constant)."""
    return '[withheld]'


class CommandEvidenceItemsTest(unittest.TestCase):
    """Pins behaviour with a rule and values supplied by the test."""

    def test_one_item_per_string_in_order_with_given_rule_and_end(self):
        commands = ('alpha', 'beta', 'gamma')
        items = command_evidence_items(commands, 10, _kept_text,
                                       'no-result-known')
        self.assertEqual(
            items,
            [{'command': 'kept:alpha', 'end': 'no-result-known'},
             {'command': 'kept:beta', 'end': 'no-result-known'},
             {'command': 'kept:gamma', 'end': 'no-result-known'}])

    def test_each_item_carries_the_rule_text_and_the_given_end(self):
        # A different rule and a different end value, still supplied by
        # the test: the item text is exactly what the rule returns.
        commands = ['one', 'two']
        items = command_evidence_items(commands, 5, _withheld_text,
                                       end='END-VALUE')
        self.assertEqual(
            items,
            [{'command': '[withheld]', 'end': 'END-VALUE'},
             {'command': '[withheld]', 'end': 'END-VALUE'}])

    def test_rule_may_return_various_kept_texts(self):
        def rule(command):
            return command + '!!'
        items = command_evidence_items(['x'], 3, rule, end=None)
        self.assertEqual(items, [{'command': 'x!!', 'end': None}])

    def test_absent_value_gives_an_empty_list(self):
        self.assertEqual(command_evidence_items(None, 3, _kept_text,
                                                end='e'), [])

    def test_limit_below_the_count_keeps_all(self):
        commands = ('only',)
        items = command_evidence_items(commands, 1, _kept_text, end='e')
        self.assertEqual(items, [{'command': 'kept:only', 'end': 'e'}])


class LimitTest(unittest.TestCase):
    def test_only_the_first_up_to_the_bound_are_kept(self):
        commands = ('a', 'b', 'c', 'd', 'e')
        items = command_evidence_items(commands, 2, _kept_text, end='e')
        self.assertEqual(
            items,
            [{'command': 'kept:a', 'end': 'e'},
             {'command': 'kept:b', 'end': 'e'}])

    def test_bound_equal_to_the_count_keeps_them_all(self):
        commands = ('a', 'b')
        items = command_evidence_items(commands, 2, _kept_text, end='e')
        self.assertEqual(
            items,
            [{'command': 'kept:a', 'end': 'e'},
             {'command': 'kept:b', 'end': 'e'}])


class RefusalTest(unittest.TestCase):
    """Refusals raise the module's error with its fixed code; nothing
    of the refused value is kept."""

    def assertRefused(self, commands, limit, render, end):
        with self.assertRaises(CommandListError) as ctx:
            command_evidence_items(commands, limit, render, end)
        self.assertEqual(ctx.exception.code, INVALID_COMMANDS)

    def test_value_that_is_not_a_list_is_refused(self):
        self.assertRefused('alpha beta', 3, _kept_text, end='e')
        self.assertRefused({'command': 'alpha'}, 3, _kept_text, end='e')
        self.assertRefused(('alpha',), 3, _kept_text, end='e')
        self.assertRefused(17, 3, _kept_text, end='e')
        self.assertRefused(b'alpha', 3, _kept_text, end='e')

    def test_list_holding_anything_that_is_not_a_string_is_refused(self):
        self.assertRefused(['alpha', None], 3, _kept_text, end='e')
        self.assertRefused(['alpha', 7], 3, _kept_text, end='e')
        self.assertRefused([b'alpha'], 3, _kept_text, end='e')
        self.assertRefused([['alpha']], 3, _kept_text, end='e')

    def test_empty_list_is_a_list_of_strings_and_keeps_nothing(self):
        self.assertEqual(command_evidence_items([], 3, _kept_text,
                                                end='e'), [])

    def test_bound_that_is_not_a_positive_whole_number_is_refused(self):
        self.assertRefused(['alpha'], 0, _kept_text, end='e')
        self.assertRefused(['alpha'], -2, _kept_text, end='e')
        self.assertRefused(['alpha'], 1.5, _kept_text, end='e')
        self.assertRefused(['alpha'], '3', _kept_text, end='e')
        self.assertRefused(['alpha'], True, _kept_text, end='e')
        self.assertRefused(['alpha'], False, _kept_text, end='e')
        self.assertRefused(['alpha'], None, _kept_text, end='e')

    def test_rule_that_is_not_callable_is_refused(self):
        self.assertRefused(['alpha'], 3, 'not-callable', end='e')
        self.assertRefused(['alpha'], 3, 42, end='e')
        self.assertRefused(['alpha'], 3, None, end='e')
        self.assertRefused(['alpha'], 3, ['render'], end='e')

    def test_error_is_the_module_s_own_error_with_the_fixed_code(self):
        with self.assertRaises(CommandListError) as ctx:
            command_evidence_items(['alpha'], 0, _kept_text, end='e')
        self.assertIs(ctx.exception.__class__, CommandListError)
        self.assertEqual(ctx.exception.code, INVALID_COMMANDS)
        self.assertEqual(ctx.exception.args[0],
                         'limit must be a positive whole number')

    def test_a_refused_value_is_refused_whether_it_is_valid_or_not(self):
        # A good commands value is still refused when the bound or the
        # rule is bad: nothing of it is kept.
        good = ['alpha', 'beta']
        self.assertRefused(good, 0, _kept_text, end='e')
        self.assertRefused(good, 3, 'not-callable', end='e')

    def test_nothing_of_a_refused_value_is_kept(self):
        # Nothing of it is kept: the call raises; no item, partial item
        # or kept text can be observed from it.
        with self.assertRaises(CommandListError):
            command_evidence_items(['alpha', 'beta'], 1, _kept_text,
                                   end='e')
        with self.assertRaises(CommandListError):
            command_evidence_items(['alpha', 7], 3, _kept_text, end='e')


class ModuleBoundariesTest(unittest.TestCase):
    """The new module uses no other llmtool module, and no module of
    llmtool uses it yet."""

    def test_module_source_imports_no_other_llmtool_module(self):
        source = Path(gateway_command_list.__file__).read_text(
            encoding='utf-8')
        tree = ast.parse(source)
        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ''
                if node.level > 0:
                    base = 'llmtool.' + base if base else 'llmtool'
                imported.append(base)
        self.assertEqual(
            [name for name in imported
             if name == 'llmtool' or name.startswith('llmtool.')],
            [],
            'the new module must use no other llmtool module')

    def test_importing_the_module_pulls_in_no_other_llmtool_module(self):
        sys.modules.pop('llmtool.gateway_command_list', None)
        before = {name for name in sys.modules
                  if name.startswith('llmtool.')}
        importlib.import_module('llmtool.gateway_command_list')
        after = {name for name in sys.modules
                 if name.startswith('llmtool.')}
        self.assertEqual(after - before, {'llmtool.gateway_command_list'},
                         'importing the module pulled in other llmtool '
                         'modules')

    def test_no_llmtool_module_uses_it_yet(self):
        package_dir = Path(gateway_command_list.__file__).resolve().parent
        self_module = Path(gateway_command_list.__file__).resolve()
        for path in sorted(package_dir.glob('*.py')):
            if path.resolve() == self_module:
                continue
            self.assertNotIn(
                'gateway_command_list',
                path.read_text(encoding='utf-8'),
                f'{path.name} uses the new module before the gateway '
                f'wiring item')


if __name__ == '__main__':
    unittest.main()
