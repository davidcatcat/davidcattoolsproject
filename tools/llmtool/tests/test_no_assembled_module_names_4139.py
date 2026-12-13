"""#4139: no llmtool module assembles the remote run process module name.

The remote run process module's pin lists every module that names it, so a
module must not hide a reference by building that name from pieces. This test
reads the package source only; it starts no subprocess and uses no network.
"""

from __future__ import annotations

import ast
from pathlib import Path
import unittest

_PACKAGE_ROOT = Path(__file__).resolve().parent.parent / 'llmtool'
_MODULE_NAME = 'remote_run_process'


def _string_value(node):
    """Return the string a literal expression builds, or None if not constant."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _string_value(node.left)
        right = _string_value(node.right)
        if left is not None and right is not None:
            return left + right
        return None
    if isinstance(node, ast.JoinedStr):
        return _joined_values(node.values)
    if isinstance(node, ast.FormattedValue):
        if node.conversion == -1 and node.format_spec is None:
            return _string_value(node.value)
        return None
    return None


def _joined_values(values):
    parts = []
    for value in values:
        part = _string_value(value)
        if part is None:
            return None
        parts.append(part)
    return ''.join(parts)


def assembled_names(source):
    """Return every string value built by joining constant pieces."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.BinOp, ast.JoinedStr)):
            value = _string_value(node)
        elif (isinstance(node, ast.Call) and
              isinstance(node.func, ast.Attribute) and
              node.func.attr == 'join' and
              isinstance(node.func.value, ast.Constant) and
              node.func.value.value == '' and
              len(node.args) == 1 and
              isinstance(node.args[0], (ast.List, ast.Tuple, ast.Set))):
            value = _joined_values(node.args[0].elts)
        else:
            continue
        if value is not None:
            names.add(value)
    return names


def assembles_module_name(source):
    """True when joining constant pieces yields the module name.

    A relative import builds '.remote_run_process', which still names the
    module, so the name is looked for inside each assembled value.
    """
    return any(_MODULE_NAME in value for value in assembled_names(source))


class NoAssembledModuleNamesTest(unittest.TestCase):
    def test_no_module_builds_the_remote_run_process_name_from_pieces(self):
        offenders = []
        scanned = 0
        for path in sorted(_PACKAGE_ROOT.rglob('*.py')):
            scanned += 1
            if assembles_module_name(path.read_text(encoding='utf-8')):
                offenders.append(path.relative_to(_PACKAGE_ROOT).as_posix())
        self.assertGreater(scanned, 0)
        self.assertEqual(offenders, [])

    def test_reader_of_places_names_the_module_plainly(self):
        text = (_PACKAGE_ROOT / 'place_catalogue.py').read_text(encoding='utf-8')
        self.assertIn('from . import remote_run_process', text)

    def test_assembled_names_include_known_forms(self):
        for source in (
            "_REMOTE_RUN = import_module('.remote_run_' + 'process')\n",
            "import_module(f'.remote_run_{\"process\"}')\n",
            "import_module('.remote_run_' + 'process', __package__)\n",
            "import_module(''.join(['remote_run_', 'process']))\n",
        ):
            with self.subTest(source=source):
                self.assertTrue(assembles_module_name(source))


if __name__ == '__main__':
    unittest.main()
