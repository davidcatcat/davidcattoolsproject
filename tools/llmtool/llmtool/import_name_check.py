"""Renamed-helper check for tools/llmtool imports (#3210).

A merge once let through ``from m import n`` after ``m`` had renamed ``n``, and
the whole tool stopped at import time. ``renamed_name_references`` reports every
(importing file, module, name) where a file takes a name from a module in the
supplied map and that module no longer defines the name at module level.

Pure and read-only, like ``main_incident_graph`` (whose module-name, package,
defined-name and chain helpers it builds on): it takes an already-read
``{path: source text}`` map, never touches Git, the file system, a subprocess or
the network, never mutates its input and returns a new value in a fixed order.
It is not wired into any command.

Two reference forms are checked: ``from m import n`` (also relative, resolved
against the importing module's package) and an attribute read through a module
alias (``import m as x; x.n``, ``from pkg import m; m.n``, ``import a.b;
a.b.n``).

The check is conservative: a doubtful reference is never reported.

* the name is a submodule present in the map, or the importer itself imports
  that submodule by name;
* the module is outside the map, does not parse, has a star import, calls
  ``globals()`` or binds a module-level ``__getattr__`` of any kind (a
  definition, an assignment or an import of that name);
* a from-package name that the package ``__init__`` defines is checked against
  that definition and is not treated as a same-named submodule;
* an alias that is bound more than once, rebound by any other statement
  (assignment, parameter, loop variable, definition, ``global``, ``del`` and so
  on) or used in a file with a star import is not followed;
* attribute Store and Del contexts are not reads;
* a dunder name (``__version__``, ``__dict__`` and so on) is never reported,
  and a package ``__init__`` wins over a same-named module file, as in Python.

An importer that does not parse is listed in ``unparsable`` and is never a
finding. Guarded imports (``try`` / ``except ImportError``) are still reported.
"""

from __future__ import annotations

import ast

from . import main_incident_graph as graph


def _dunder(name):
    """True for a ``__name__``-style attribute (#3210 false refusal).

    Every module object has dunder attributes it never defines in source
    (``__dict__``, ``__class__``, ``__name__`` and the rest), and a dunder is
    never a renamed helper, so a dunder name is never reported.
    """
    return len(name) > 4 and name.startswith('__') and name.endswith('__')


def _module_index(files):
    """{module: path} like ``graph._index``, but a package wins over a same-named module.

    Python imports the package directory when ``x/__init__.py`` and ``x.py``
    sit side by side (``tools/llmtool/llmtool/`` next to the
    ``tools/llmtool/llmtool.py`` launcher), so its ``__init__`` is the module
    the importer gets (#3210 false refusal on ``llmtool.__version__``).
    """
    index = graph._index(files)
    for path in sorted(path for path in files if graph.is_package(path)):
        name = graph.module_name(path)
        if name is not None:
            index[name] = path
    return index


def _definitions(tree):
    """Module-level names a tree defines, or None when the set cannot be trusted."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(alias.name == '*' for alias in node.names):
            return None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == 'globals':
            return None
        if isinstance(node, ast.Global):
            names.update(node.names)
        elif isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    graph._top_level(tree.body, names)
    if '__getattr__' in names:
        return None
    return frozenset(names)


def _rebound(tree):
    """Names bound anywhere in tree by something other than an import statement."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            out.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, ast.arg):
            out.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            out.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            out.update(node.names)
        else:
            kind = type(node).__name__
            if kind in ('MatchAs', 'MatchStar') and getattr(node, 'name', None):
                out.add(node.name)
            elif kind == 'MatchMapping' and getattr(node, 'rest', None):
                out.add(node.rest)
    return out


def _scan(path, tree, index, infos):
    """Return {(module, name)} one parsed importer takes from a name-less module."""
    module, package = graph.module_name(path), graph.is_package(path)
    found, aliases, imported, star = set(), {}, set(), False

    def missing(target, name):
        info = infos.get(target)
        if info is None:
            return False
        return name not in info and not _dunder(name) and target + '.' + name not in index

    def bind(name, target):
        # None marks a binding that is not a known module of the map.
        aliases.setdefault(name, set()).add(target)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.update(graph._with_parents(alias.name))
                top = alias.name.split('.')[0]
                bind(alias.asname or top, alias.name if alias.asname else top)
        elif isinstance(node, ast.ImportFrom):
            base = graph._base(module, package, node.level)
            target = '' if base is None else \
                '.'.join(part for part in (base, node.module or '') if part)
            for alias in node.names:
                if alias.name == '*':
                    star = True
                    continue
                bound = alias.asname or alias.name
                if not target:
                    bind(bound, None)
                    continue
                sub = target + '.' + alias.name
                imported.update((target, sub))
                if missing(target, alias.name):
                    found.add((target, alias.name))
                # The bound name is the submodule only when the package itself
                # does not define the same name (or is not a checkable module).
                if sub in index and (target not in infos or (
                        infos[target] is not None and alias.name not in infos[target])):
                    bind(bound, sub)
                else:
                    bind(bound, None)
    if star:
        return found
    rebound = _rebound(tree)
    valid = {name: next(iter(targets)) for name, targets in aliases.items()
             if name not in rebound and len(targets) == 1 and None not in targets}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute) or not isinstance(node.ctx, ast.Load):
            continue
        chain = graph._chain(node)
        if not chain or chain[0] not in valid:
            continue
        used_module, _, name = '.'.join([valid[chain[0]]] + chain[1:]).rpartition('.')
        if used_module and used_module + '.' + name not in imported \
                and missing(used_module, name):
            found.add((used_module, name))
    return found


def renamed_name_references(files):
    """Report names taken from a module in files that it no longer defines.

    files is ``{path: source text}``. Returns a new dict: ``findings`` (sorted
    list of ``(importing path, module, name)``) and ``unparsable`` (sorted
    paths of importers that did not parse). A non-dict files gives empty lists.
    """
    result = {'findings': [], 'unparsable': []}
    if not isinstance(files, dict):
        return result
    index = _module_index(files)
    paths = sorted(path for path in files
                   if isinstance(path, str) and graph.module_name(path) is not None)
    trees = {path: graph.parse(files[path], path) for path in paths}
    infos = {}
    for module, path in index.items():
        tree = trees[path]
        infos[module] = None if tree is None else _definitions(tree)
    findings = []
    for path in paths:
        if trees[path] is None:
            result['unparsable'].append(path)
            continue
        for module, name in _scan(path, trees[path], index, infos):
            findings.append((path, module, name))
    result['findings'] = sorted(findings)
    return result
