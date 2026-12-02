"""Static import-name check for stale references across ``tools/llmtool``.

Pure and read-only: :func:`check_import_names` takes an already-read
``{path: source text}`` map of ``tools/llmtool`` files and returns a new
value. Nothing here calls Git, touches the file system or the network, and
inputs are never mutated. It reuses the module-name, package, parse,
defined-name and used-name helpers from :mod:`llmtool.main_incident_graph`
instead of copying them, and it is not wired into any command.

For every file in the map it reports each ``(importing file, module, name)``
where the file takes ``name`` from ``module`` -- in the
``from m import n`` form or in the module-attribute form (``import m`` then
``m.n``) -- and ``module`` is in the map but no longer binds ``name`` at
module level, as in a merge that took a file over while its target module
renamed the referenced helper.

The check is conservative so it never reports a false positive: a name is
not reported when it may be a submodule present in the map, when the target
module is outside the map (its source was not supplied, so its definitions
are unknown), when the target does not parse, when the target has a star
import, or when the target defines a module-level ``getattr`` hook (a
``__getattr__`` or other ``getattr`` call at module level can satisfy a
missing name dynamically). Files that do not parse are listed in
``unparsable`` and are not reported as findings. Output order is
deterministic: findings are sorted by (importing file, module, name) and
``unparsable`` by path.
"""

from __future__ import annotations

import ast

from .main_incident_graph import (module_name, parse,
                                  defined_names, used_names)

_TRY = tuple(kind for kind in (ast.Try, getattr(ast, 'TryStar', None)) if kind is not None)
_MATCH = getattr(ast, 'Match', None)


def _module_level_nodes(tree):
    """Yield the module-level statements of a parsed module.

    Yields the top-level statements and the bodies of module-level
    compound statements (``if``, ``try``, ``for``, ``while``, ``with``,
    ``match``). Function, method and class bodies run later, not at
    module level, so their bodies are not descended into; their defining
    statements are yielded so their names can be inspected.
    """
    def visit(body):
        for node in body:
            yield node
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                continue
            if isinstance(node, ast.If):
                yield from visit(node.body)
                yield from visit(node.orelse)
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                yield from visit(node.body)
                yield from visit(node.orelse)
            elif isinstance(node, ast.While):
                yield from visit(node.body)
                yield from visit(node.orelse)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                yield from visit(node.body)
            elif isinstance(node, _TRY):
                yield from visit(node.body)
                for handler in node.handlers:
                    yield from visit(handler.body)
                yield from visit(node.orelse)
                yield from visit(node.finalbody)
            elif _MATCH is not None and isinstance(node, _MATCH):
                for case in node.cases:
                    yield from visit(case.body)

    yield from visit(tree.body)


def _has_module_level_star_import(tree):
    """True when the module runs a ``from ... import *`` at module level.

    A star import may bind any name, so nothing is reported against such
    a module. True when the tree is None as well.
    """
    if tree is None:
        return True
    for node in _module_level_nodes(tree):
        if isinstance(node, ast.ImportFrom) \
                and any(alias.name == '*' for alias in node.names):
            return True
    return False


def _bound_names(node):
    """Name targets bound by one assignment statement, or an empty tuple."""
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, ast.AnnAssign):
        targets = [node.target]
    else:
        return ()
    out = []
    for target in targets:
        if isinstance(target, ast.Name):
            out.append(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            out.extend(item.id for item in target.elts
                       if isinstance(item, ast.Name))
    return tuple(out)


def _has_module_level_getattr_hook(tree):
    """True when the module has a module-level ``getattr`` hook.

    A module-level ``def __getattr__`` (PEP 562), any other
    module-level binding of the name ``__getattr__``, or a
    ``getattr(...)`` call in module-level scope can supply a name
    dynamically, so nothing is reported against such a module. True when
    the tree is None as well.
    """
    if tree is None:
        return True
    for node in _module_level_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            if node.name == '__getattr__':
                return True
            continue
        if '__getattr__' in _bound_names(node):
            return True
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call):
                continue
            func = sub.func
            if isinstance(func, ast.Name) and func.id == 'getattr':
                return True
            if isinstance(func, ast.Attribute) and func.attr == 'getattr':
                return True
    return False


def check_import_names(files):
    """Report names an importer takes from a mapped module that no longer defines them.

    ``files`` maps ``tools/llmtool`` Python file paths (see
    :mod:`llmtool.main_incident_graph` for the accepted path spellings) to
    source texts. Returns a new dict with ``findings``, a sorted list of
    ``(importing_file, module, name)`` tuples where the importing file
    takes ``name`` from ``module`` in the ``from-module-import-name`` form
    or the module-attribute form, ``module`` resolves to a file in
    ``files`` but does not bind ``name`` at module level; and
    ``unparsable``, a sorted list of the paths in ``files`` whose source
    text is not a str or does not parse (listed separately, never
    reported as a finding). Nothing is reported when the name may be a
    submodule present in the map, when the target module is outside the
    map, when the target does not parse, or when the target has a star
    import or a module-level ``getattr`` hook. Deterministic; read-only.
    """
    files = files if isinstance(files, dict) else {}
    str_paths = sorted(path for path in files if isinstance(path, str))
    unparsable = [path for path in str_paths if parse(files[path]) is None]
    unparsable_set = set(unparsable)
    index = {}
    for path in str_paths:
        name = module_name(path)
        if name is not None:
            index.setdefault(name, path)
    suppressed, defined = {}, {}
    for module, target_path in sorted(index.items()):
        tree = parse(files[target_path], target_path)
        if tree is None:
            suppressed[module] = True  # Target does not parse.
            continue
        if _has_module_level_star_import(tree) \
                or _has_module_level_getattr_hook(tree):
            suppressed[module] = True  # A name may be bound dynamically.
            continue
        suppressed[module] = False
        defined[module] = defined_names(files[target_path]) or set()
    findings = []
    for path in sorted(str_paths):
        if path in unparsable_set:
            continue
        used = used_names(path, files[path])
        if used is None:
            continue
        for module, name in sorted(used):
            if name == '*' or suppressed.get(module):
                continue
            target_path = index.get(module)
            if target_path is None:
                continue  # Target outside the map: definitions unknown.
            if module + '.' + name in index:
                continue  # The name may be a submodule present in the map.
            if name not in defined[module]:
                findings.append((path, module, name))
    return {'findings': sorted(findings), 'unparsable': unparsable}
