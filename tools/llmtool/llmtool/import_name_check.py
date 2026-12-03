"""Renamed-helper check for tools/llmtool imports (#3210).

A merge once let through ``from .x import helper`` after ``x`` had renamed
``helper``, and every llmtool command stopped at import time. This module finds
that shape statically: a file takes a name from a module of the supplied map and
that module no longer defines the name at module level.

Pure and read-only: ``missing_imported_names`` takes a ``{path: source text}``
map of ``tools/llmtool`` (read by the caller at the SHA under study) and returns
a new value. No Git, file system, subprocess or network access; inputs are not
mutated; the output order is sorted and deterministic. It is not wired into any
command. Module names, package rules, relative-import resolution and
module-level definitions come from ``main_incident_graph``.

Two reference forms are checked:

* ``from m import name`` (absolute or relative; a relative reference is
  resolved against the importing module's package first);
* ``m.name`` read through a module alias bound by ``import m``, ``import m as x``
  or ``from pkg import m`` where ``m`` is a module of the map.

The check is conservative and reports nothing when it cannot be sure:

* the target module is outside the map, does not parse, contains a star import
  or binds a module-level ``__getattr__`` hook by any means (def, assignment or
  import), or the name is itself a submodule of the map;
* the name is a dunder name such as ``__name__``;
* the reference sits in a ``try`` body whose handler catches ``ImportError``,
  ``ModuleNotFoundError``, ``AttributeError``, ``Exception`` or everything;
* the alias is bound more than once to different things, or rebound by any
  non-import binding (assignment, parameter, loop target, ...) anywhere in the
  importing file;
* the attribute is written or deleted (``m.name = v``, ``del m.name``).

A file of the map that does not parse is listed in ``unparsable`` and is never
a finding. Dynamic imports and ``globals()`` tricks are not seen.
"""

from __future__ import annotations

import ast

from . import main_incident_graph as graph

_GUARD_NAMES = frozenset({'ImportError', 'ModuleNotFoundError', 'AttributeError',
                          'Exception', 'BaseException'})
_HOOK = '__getattr__'


def _handler_names(handler):
    kind = handler.type
    if kind is None:
        return {'BaseException'}
    nodes = kind.elts if isinstance(kind, ast.Tuple) else [kind]
    names = set()
    for node in nodes:
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
    return names


def _guarded(tree):
    """ids of nodes inside a try body whose handlers may swallow a missing name."""
    out = set()
    for node in ast.walk(tree):
        if graph._TRY and isinstance(node, graph._TRY):
            if any(_handler_names(handler) & _GUARD_NAMES for handler in node.handlers):
                for stmt in node.body:
                    out.update(id(sub) for sub in ast.walk(stmt))
    return out


def _extra_bound(tree):
    """Names bound in ways ``defined_names`` does not see (over-approximation)."""
    out = set()
    alias_kind = getattr(ast, 'TypeAlias', None)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            out.update(node.names)
        elif isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
            out.add(node.target.id)
        elif alias_kind is not None and isinstance(node, alias_kind):
            if isinstance(node.name, ast.Name):
                out.add(node.name.id)
    return out


def _has_star_import(tree):
    return any(isinstance(node, ast.ImportFrom) and any(a.name == '*' for a in node.names)
               for node in ast.walk(tree))


class _Target:
    """What a target module defines; ``None`` from ``_target`` means 'cannot judge'."""

    def __init__(self, names):
        self.names = names


def _target(name, index, files, cache):
    """Names defined by module ``name`` of the map, or None when it cannot be judged."""
    if name in cache:
        return cache[name]
    result = None
    path = index.get(name)
    if path is not None:
        tree = graph.parse(files[path], path)
        if tree is not None and not _has_star_import(tree):
            names = graph.defined_names(files[path])
            if names is not None:
                names = names | _extra_bound(tree)
                if _HOOK not in names:
                    result = _Target(names)
    cache[name] = result
    return result


def _defines(module, name, index, files, cache):
    """True when ``module.name`` exists or cannot be judged missing."""
    if name.startswith('__') and name.endswith('__'):
        return True
    target = _target(module, index, files, cache)
    if target is None:
        return True
    return name in target.names or (module + '.' + name) in index


def _non_import_bindings(tree):
    """Every name bound by something other than an import statement, in any scope."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            out.add(node.id)
        elif isinstance(node, ast.arg):
            out.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            out.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            out.update(node.names)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            out.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            out.add(node.rest)
    return out


def _check_file(path, tree, index, files, cache):
    """Return the set of (module, name) the file takes from a module that lacks the name."""
    module, package = graph.module_name(path), graph.is_package(path)
    guarded = _guarded(tree)
    found = set()
    bound = {}  # alias name -> set of module names (None for 'not a map module')

    def bind(name, target):
        bound.setdefault(name, set()).add(target if target in index else None)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bind(alias.asname, alias.name)
                else:
                    top = alias.name.split('.')[0]
                    bind(top, top)
        elif isinstance(node, ast.ImportFrom):
            base = graph._base(module, package, node.level)
            target = '.'.join(part for part in (base or '', node.module or '') if part)
            if base is None or not target:
                continue
            for alias in node.names:
                if alias.name == '*':
                    continue
                bind(alias.asname or alias.name, target + '.' + alias.name)
                if id(node) not in guarded and not _defines(target, alias.name, index, files, cache):
                    found.add((target, alias.name))

    shadowed = _non_import_bindings(tree)
    aliases = {name: next(iter(targets)) for name, targets in bound.items()
               if name not in shadowed and len(targets) == 1 and None not in targets}

    def value_module(chain):
        """The map module an attribute chain denotes, or None when unknown."""
        current = aliases.get(chain[0])
        for attr in chain[1:]:
            if current is None:
                return None
            nxt = current + '.' + attr
            target = _target(current, index, files, cache)
            if target is not None and attr in target.names:
                return None  # a re-exported or defined object: not a module we track
            current = nxt if nxt in index else None
        return current

    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
                and id(node) not in guarded):
            chain = graph._chain(node.value)
            if not chain:
                continue
            current = value_module(chain)
            if current is not None and not _defines(current, node.attr, index, files, cache):
                found.add((current, node.attr))
    return found


def missing_imported_names(files):
    """Return the names files take from a module of ``files`` that no longer defines them.

    ``files`` maps ``tools/llmtool`` Python paths to source texts. Returns a new
    dict: ``findings`` (sorted ``(importing path, module, name)`` tuples) and
    ``unparsable`` (sorted paths of ``.py`` files that did not parse; they are
    never findings). A non-dict input is treated as an empty map.
    """
    files = files if isinstance(files, dict) else {}
    index = graph._index(files)
    cache = {}
    findings, unparsable = set(), set()
    for path in sorted(path for path in files if isinstance(path, str) and path.endswith('.py')):
        tree = graph.parse(files[path], path)
        if tree is None:
            unparsable.add(path)
            continue
        for module, name in _check_file(path, tree, index, files, cache):
            findings.add((path, module, name))
    return {'findings': sorted(findings), 'unparsable': sorted(unparsable)}
