"""#3094 guard: every llmtool package module loads on Python 3.9.

pyproject.toml declares requires-python >=3.9 and the npm launcher accepts
Python 3.9, so the package must not use syntax or run-time forms that 3.9
rejects. This test runs under the CI Python and checks each ``.py`` file
under ``tools/llmtool/llmtool`` statically:

* the file parses with the 3.9 grammar (``ast.parse`` ``feature_version``);
* without ``from __future__ import annotations``, no annotation that Python
  evaluates at definition time uses the ``X | Y`` union form;
* no ``isinstance`` or ``issubclass`` call passes an ``X | Y`` union.

Files are located from this test file, never from the cwd or HOME. The test
imports nothing from the package, starts no subprocess and uses no network.
"""

import ast
import unittest
from pathlib import Path


_PACKAGE_ROOT = Path(__file__).resolve().parent.parent / 'llmtool'
_FLOOR = (3, 9)


def _has_union(node):
    return any(isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr)
               for sub in ast.walk(node))


def _postponed(tree):
    return any(isinstance(stmt, ast.ImportFrom) and stmt.module == '__future__'
               and any(alias.name == 'annotations' for alias in stmt.names)
               for stmt in tree.body)


def _evaluated_annotations(body):
    """Yield annotations Python evaluates when the code is defined.

    Module and class level variable annotations and every function's
    parameter and return annotations are evaluated; variable annotations
    inside a function body are not.
    """
    for stmt in body:
        if isinstance(stmt, ast.AnnAssign):
            yield stmt.annotation
        elif isinstance(stmt, ast.ClassDef):
            yield from _evaluated_annotations(stmt.body)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield from _function_annotations(stmt)
        else:
            yield from _nested(stmt)


def _function_annotations(func):
    args = func.args
    params = args.posonlyargs + args.args + args.kwonlyargs
    params += [arg for arg in (args.vararg, args.kwarg) if arg is not None]
    for param in params:
        if param.annotation is not None:
            yield param.annotation
    if func.returns is not None:
        yield func.returns
    for stmt in func.body:
        yield from _nested_defs(stmt)


def _nested(stmt):
    """Module or class level compound statements (if, try, with, ...)."""
    for field in ('body', 'orelse', 'finalbody'):
        yield from _evaluated_annotations(getattr(stmt, field, None) or ())
    for handler in getattr(stmt, 'handlers', None) or ():
        yield from _evaluated_annotations(handler.body)


def _nested_defs(node):
    """Functions and classes defined anywhere inside a function body."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        yield from _function_annotations(node)
    elif isinstance(node, ast.ClassDef):
        yield from _evaluated_annotations(node.body)
    else:
        for child in ast.iter_child_nodes(node):
            yield from _nested_defs(child)


def python39_problems(source, filename):
    """Return the reasons ``source`` would not load on Python 3.9."""
    try:
        tree = ast.parse(source, filename, feature_version=_FLOOR)
    except SyntaxError as exc:
        return ['does not parse with the Python 3.9 grammar: %s' % exc.msg]
    problems = []
    if not _postponed(tree):
        if any(_has_union(ann) for ann in _evaluated_annotations(tree.body)):
            problems.append('uses an X | Y union in an annotation without '
                            'from __future__ import annotations')
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in ('isinstance', 'issubclass')
                and len(node.args) >= 2 and _has_union(node.args[1])):
            problems.append('passes an X | Y union to %s' % node.func.id)
    return problems


class Python39ImportFloorTests(unittest.TestCase):

    def test_package_files_load_on_python39(self):
        files = sorted(path for path in _PACKAGE_ROOT.rglob('*.py')
                       if '__pycache__' not in path.parts)
        self.assertTrue(files)
        failures = []
        for path in files:
            name = path.relative_to(_PACKAGE_ROOT.parent).as_posix()
            source = path.read_text(encoding='utf-8')
            failures += ['%s: %s' % (name, reason)
                         for reason in python39_problems(source, name)]
        self.assertEqual(failures, [])

    def test_checker_flags_each_rejected_form(self):
        cases = {
            'grammar': 'match x:\n    case 1:\n        pass\n',
            'dataclass field': 'class A:\n    f: str | None\n',
            'parameter': 'def f(x: int | None):\n    pass\n',
            'nested return': 'def f():\n    def g() -> int | None:\n'
                             '        pass\n',
            'isinstance': 'isinstance(1, int | str)\n',
            'issubclass': ('from __future__ import annotations\n'
                           'issubclass(int, int | str)\n'),
        }
        for label, source in cases.items():
            with self.subTest(label):
                self.assertNotEqual(python39_problems(source, label), [])

    def test_checker_accepts_forms_python39_loads(self):
        cases = {
            'postponed': ('from __future__ import annotations\n'
                          'class A:\n    f: str | None\n'),
            'optional': ('from typing import Optional\n'
                         'class A:\n    f: Optional[str]\n'),
            'local variable': 'def f():\n    x: int | None = None\n',
            'string annotation': 'class A:\n    f: "str | None"\n',
            'bitwise or': 'x = 1 | 2\n',
        }
        for label, source in cases.items():
            with self.subTest(label):
                self.assertEqual(python39_problems(source, label), [])


if __name__ == '__main__':
    unittest.main()
