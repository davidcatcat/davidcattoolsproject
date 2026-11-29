"""Static inventory of main branch pins in the llmtool package.

Guards against new callers or guards pinning ``main`` unnoticed before the
target-branch migration (``docs/design/a13-1-github-target-identity-design.md``
section 1, Fail-closed refusals item 3; tracking #2793).
"""

import ast
from pathlib import Path
import unittest


PACKAGE_ROOT = Path(__file__).resolve().parents[1] / 'llmtool'

# Recorded set built from the current source at dispatch, naming only
# (relative_path, symbol, pin_kind) with no line anchors.
RECORDED_PINS = frozenset({
    ('merge_train_build.py', 'build_train', 'authenticated_main_reader'),
    ('merge_train_build.py', 'build_train', 'base_main'),
    ('review_authority.py', 'HostAuthorshipObserver.observe', 'guard_main_literal'),
    ('review_authority.py', 'RegisteredAgent.__post_init__', 'guard_main_literal'),
    ('review_dispatch.py', '_review_rules', 'authenticated_main_reader'),
    ('task_advance.py', '_publish_base_commits', 'refs_heads_main'),
    ('task_advance.py', '_publish_created_pr', 'base_main'),
    ('task_advance.py', '_publish_task_scope_bases', 'refs_heads_main'),
    ('task_lifecycle.py', 'AgentBinding.__post_init__', 'guard_main_literal'),
    ('task_review_collector.py', 'Observation.validate', 'guard_main_literal'),
    ('task_review_collector.py', 'collect_local_facts', 'guard_main_literal'),
})

_GUARD_BRANCH_NAMES = frozenset({'branch', 'branch_prefix'})


def _docstring_node(body):
    if (body and isinstance(body[0], ast.Expr) and
            isinstance(body[0].value, ast.Constant) and
            isinstance(body[0].value.value, str)):
        return body[0].value
    return None


def _branch_attr_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_main_constant(node):
    return isinstance(node, ast.Constant) and node.value == 'main'


def _scan_source(rel_path, source_text):
    """Return a set of (rel_path, symbol, pin_kind) found in ``source_text``."""
    tree = ast.parse(source_text, filename=rel_path)
    docstrings = set()
    root_doc = _docstring_node(tree.body)
    if root_doc is not None:
        docstrings.add(id(root_doc))

    findings = set()

    def visit(node, scope):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            doc = _docstring_node(node.body)
            if doc is not None:
                docstrings.add(id(doc))
            next_scope = (*scope, node.name)
            for child in ast.iter_child_nodes(node):
                visit(child, next_scope)
            return

        symbol = '.'.join(scope) if scope else '<module>'

        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in docstrings:
                if 'refs/heads/main' in node.value:
                    findings.add((rel_path, symbol, 'refs_heads_main'))
                if '--base=main' in node.value or '--base main' in node.value:
                    findings.add((rel_path, symbol, 'base_main'))

        elif isinstance(node, (ast.List, ast.Tuple)):
            elts = node.elts
            for idx in range(len(elts) - 1):
                first, second = elts[idx], elts[idx + 1]
                if (isinstance(first, ast.Constant) and first.value == '--base' and
                        _is_main_constant(second)):
                    findings.add((rel_path, symbol, 'base_main'))

        elif isinstance(node, ast.Call):
            func = node.func
            if ((isinstance(func, ast.Attribute) and
                 func.attr == 'read_authenticated_main_sha') or
                    (isinstance(func, ast.Name) and
                     func.id == 'read_authenticated_main_sha')):
                findings.add((rel_path, symbol, 'authenticated_main_reader'))

        elif isinstance(node, ast.Compare):
            prev = node.left
            for op, right in zip(node.ops, node.comparators):
                if isinstance(op, (ast.Eq, ast.NotEq)):
                    if (_is_main_constant(right) and
                            _branch_attr_name(prev) in _GUARD_BRANCH_NAMES):
                        findings.add((rel_path, symbol, 'guard_main_literal'))
                    elif (_is_main_constant(prev) and
                          _branch_attr_name(right) in _GUARD_BRANCH_NAMES):
                        findings.add((rel_path, symbol, 'guard_main_literal'))
                prev = right

        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, ())
    return findings


def _scan_package(package_root=PACKAGE_ROOT):
    found = set()
    for path in sorted(package_root.rglob('*.py')):
        rel_path = path.relative_to(package_root).as_posix()
        found.update(_scan_source(rel_path, path.read_text(encoding='utf-8')))
    return found


class TestMainBranchPinInventory(unittest.TestCase):
    """Verify no new main branch pins appear outside the recorded inventory."""

    def test_no_unrecorded_main_branch_pins(self):
        found = _scan_package()
        unexpected = sorted(found - RECORDED_PINS)
        self.assertEqual(
            unexpected,
            [],
            'Found main branch pins outside RECORDED_PINS; audit against '
            'docs/design/a13-1-github-target-identity-design.md section 1 '
            'before adding to the recorded set.',
        )

    def test_scanner_detects_all_four_pin_kinds_and_ignores_docstrings(self):
        sample = '''"""refs/heads/main --base main branch == 'main'"""

def new_caller():
    """read_authenticated_main_sha() refs/heads/main"""
    # branch == 'main'
    cmd_a = ['git', 'ls-remote', '--heads', 'origin', 'refs/heads/main']
    cmd_b = ['gh', 'pr', 'create', '--base', 'main', '--head', 'x']
    sha = task_completion.read_authenticated_main_sha()
    if branch == 'main':
        return False
    return cmd_a, cmd_b, sha
'''
        found = _scan_source('sample.py', sample)
        self.assertEqual(
            found,
            {
                ('sample.py', 'new_caller', 'refs_heads_main'),
                ('sample.py', 'new_caller', 'base_main'),
                ('sample.py', 'new_caller', 'authenticated_main_reader'),
                ('sample.py', 'new_caller', 'guard_main_literal'),
            },
        )


if __name__ == '__main__':
    unittest.main()
