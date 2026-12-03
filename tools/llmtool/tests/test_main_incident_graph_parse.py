"""Docstring contract of ``main_incident_graph.parse`` (#3379).

``parse(text, path)`` is the only entry that turns source text into a tree
for the main-incident dependency graph (#1706). These tests pin its
documented behaviour:

* valid source gives a parsed module;
* a non-str input (bytes, None, an int) gives None;
* source that does not parse, text containing a NUL character, and
  nesting deep enough to exceed recursion each give None;
* the input is not changed;
* the ``path`` argument does not change the result.

The recursion case is bounded: the deep source is only ~30 KB, the
recursion limit is lowered to 200 for the single ``parse`` call so the
parser aborts after a few hundred levels, and the original limit is always
restored, so the test finishes quickly.
"""

from __future__ import annotations

import ast
import os
import sys

_PKG_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_PARENT not in sys.path:
    sys.path.insert(0, _PKG_PARENT)

from llmtool import main_incident_graph as m  # noqa: E402

PATH = 'tools/llmtool/llmtool/main_incident_graph.py'
VALID = 'import ast\n\nX = 1\n'


def test_valid_source_returns_parsed_module():
    tree = m.parse(VALID, PATH)
    assert isinstance(tree, ast.Module)
    assert len(tree.body) == 2


def test_non_str_input_returns_none():
    for text in (b'X = 1\n', None, 42):
        assert m.parse(text, PATH) is None


def test_source_that_does_not_parse_returns_none():
    assert m.parse('def f(:\n', PATH) is None


def test_source_with_nul_character_returns_none():
    assert m.parse('X = 1\n\0Y = 2\n', PATH) is None
    # The same text without the NUL parses, so None comes from the NUL.
    assert m.parse('X = 1\nY = 2\n', PATH) is not None


def test_nesting_deep_enough_to_exceed_recursion_returns_none():
    # 5000 nested ``if`` statements: far beyond the lowered limit, yet the
    # source stays small, so the parser aborts early and the test finishes
    # quickly.
    deep = 'if x:\n' * 5000
    original = sys.getrecursionlimit()
    sys.setrecursionlimit(200)
    try:
        tree = m.parse(deep, PATH)
    finally:
        sys.setrecursionlimit(original)
    assert tree is None


def test_input_is_not_changed():
    valid, broken = VALID, 'def f(:\n'
    before_valid, before_broken = valid, broken
    m.parse(valid, PATH)
    m.parse(broken, PATH)
    assert valid is before_valid and valid == before_valid
    assert broken is before_broken and broken == before_broken


def test_path_argument_does_not_change_result():
    tree_a = m.parse(VALID, PATH)
    tree_b = m.parse(VALID, 'llmtool/other.py')
    assert tree_a is not None and tree_b is not None
    assert ast.dump(tree_a) == ast.dump(tree_b)
