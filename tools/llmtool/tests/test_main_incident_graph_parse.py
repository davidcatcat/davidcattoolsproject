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

The recursion case is bounded and finishes quickly without changing
any interpreter state: the deep source is 5000 nested ``if``
statements, and the parser aborts early -- with ``RecursionError``
once the nesting exceeds the interpreter's recursion limit (older
CPython) or with the 3.12+ ``SourceTooDeep`` ``ValueError`` (fixed
threshold of 500) -- both of which ``parse`` catches and turns into
``None``.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import os

_HERE = os.path.dirname(os.path.abspath(__file__))

# Repository locations of the module under test, in order of likelihood:
# the normal layout (tests/ and llmtool/ as siblings under tools/llmtool),
# a run from the repository root or from tools/llmtool, and a checkout
# that places the llmtool package at the repository root.
_CANDIDATES = tuple(
    os.path.abspath(p)
    for p in (
        os.path.join(_HERE, os.pardir, 'llmtool', 'main_incident_graph.py'),
        os.path.abspath('tools/llmtool/llmtool/main_incident_graph.py'),
        os.path.abspath('llmtool/main_incident_graph.py'),
    )
)


def _load_module_under_test():
    """Import the module under test robustly and return it.

    Loads it straight from the file when one of the known repository
    locations is intact, then falls back to importing it by name; no
    sys.path or sys.modules entry is added or changed.
    """
    for path in _CANDIDATES:
        if not os.path.isfile(path):
            continue
        spec = importlib.util.spec_from_file_location(
            'main_incident_graph_under_test', path)
        if spec is not None and spec.loader is not None:
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    for name in ('llmtool.main_incident_graph', 'main_incident_graph'):
        try:
            return importlib.import_module(name)
        except ImportError:
            pass
    raise ImportError('cannot locate llmtool/main_incident_graph.py')


m = _load_module_under_test()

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
    # Bounded and quick, with no interpreter state changed: 5000 nested
    # ``if`` statements is far beyond the recursion limit the parser
    # tolerates on older CPython (RecursionError at roughly the
    # interpreter's recursion limit, about 1500 by default) and beyond
    # the 3.12+ tokenizer's fixed 500 source-nesting threshold
    # (SourceTooDeep, a ValueError). parse catches both, and the abort
    # happens after only a few thousand levels, so the case finishes
    # quickly on any platform.
    deep = 'if x:\n' * 5000
    assert m.parse(deep, PATH) is None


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
