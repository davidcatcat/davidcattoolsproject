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

from .main_incident_graph import (module_name, is_package, parse,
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


_COMP_NODES = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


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
    if '__getattr__' in _scope_bindings(tree.body):
        return True
    for node in _module_level_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            continue
        if isinstance(node, ast.Import):
            if any((alias.asname or alias.name.split('.')[0]) == '__getattr__'
                   for alias in node.names):
                return True
            continue
        if isinstance(node, ast.ImportFrom):
            if any((alias.asname or alias.name) == '__getattr__'
                   for alias in node.names if alias.name != '*'):
                return True
            continue
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call):
                continue
            func = sub.func
            if isinstance(func, ast.Name) and func.id == 'getattr':
                return True
            if isinstance(func, ast.Attribute) and func.attr == 'getattr':
                return True
    return False


def _collect_target_names(target, out):
    """Collect simple identifier names bound by an assignment/for/with target."""
    if isinstance(target, ast.Name):
        out.add(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for item in target.elts:
            _collect_target_names(item, out)
    elif isinstance(target, ast.Starred):
        _collect_target_names(target.value, out)


def _collect_pattern_names(pattern, out):
    """Collect identifier names bound by a structural match pattern."""
    if pattern is None:
        return
    if isinstance(pattern, (ast.MatchAs, ast.MatchStar)):
        if pattern.name:
            out.add(pattern.name)
        if isinstance(pattern, ast.MatchAs):
            _collect_pattern_names(pattern.pattern, out)
    elif isinstance(pattern, (ast.MatchSequence, ast.MatchOr)):
        for sub in pattern.patterns:
            _collect_pattern_names(sub, out)
    elif isinstance(pattern, ast.MatchMapping):
        for sub in pattern.patterns:
            _collect_pattern_names(sub, out)
        if pattern.rest:
            out.add(pattern.rest)
    elif isinstance(pattern, ast.MatchClass):
        for sub in pattern.patterns:
            _collect_pattern_names(sub, out)
        for sub in pattern.kwd_patterns:
            _collect_pattern_names(sub, out)


def _arg_names(args):
    """Return parameter names bound by a function or lambda signature."""
    out = {arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg:
        out.add(args.vararg.arg)
    if args.kwarg:
        out.add(args.kwarg.arg)
    return out


def _scope_bindings(nodes):
    """Return non-import names bound directly in the current scope."""
    out = set()

    def scan(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.add(node.name)
            for child in node.decorator_list:
                scan(child)
            if node.returns is not None:
                scan(node.returns)
            for child in (*node.args.defaults, *node.args.kw_defaults):
                if child is not None:
                    scan(child)
            return
        if isinstance(node, ast.ClassDef):
            out.add(node.name)
            for child in (*node.decorator_list, *node.bases):
                scan(child)
            for kw in node.keywords:
                scan(kw.value)
            return
        if isinstance(node, ast.Lambda):
            for child in (*node.args.defaults, *node.args.kw_defaults):
                if child is not None:
                    scan(child)
            return
        if isinstance(node, _COMP_NODES):
            scan(node.generators[0].iter)
            return
        if isinstance(node, ast.Assign):
            for target in node.targets:
                _collect_target_names(target, out)
        elif isinstance(node, ast.AnnAssign):
            _collect_target_names(node.target, out)
        elif isinstance(node, ast.AugAssign):
            _collect_target_names(node.target, out)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            _collect_target_names(node.target, out)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    _collect_target_names(item.optional_vars, out)
        elif isinstance(node, ast.ExceptHandler):
            if node.name:
                out.add(node.name)
        elif isinstance(node, ast.NamedExpr):
            _collect_target_names(node.target, out)
        elif _MATCH is not None and isinstance(node, _MATCH):
            for case in node.cases:
                _collect_pattern_names(case.pattern, out)
        for child in ast.iter_child_nodes(node):
            scan(child)

    for item in nodes:
        scan(item)
    return out


def _relative_base(module, package, level):
    """Return the package base for a relative import, '' for absolute, or None."""
    if not level:
        return ''
    if module is None:
        return None
    parts = module.split('.') if package else module.split('.')[:-1]
    keep = len(parts) - (level - 1)
    if keep < 1:
        return None
    return '.'.join(parts[:keep])


def _node_import_bindings(node, module, package):
    """Yield (local_name, target_dotted_name) pairs bound by an import node."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            top = alias.name.split('.')[0]
            yield (alias.asname or top,
                   alias.name if alias.asname else top)
    elif isinstance(node, ast.ImportFrom):
        base = _relative_base(module, package, node.level)
        target = '.'.join(part for part in (base or '', node.module or '')
                          if part)
        if base is None or not target:
            return
        for alias in node.names:
            if alias.name != '*':
                yield (alias.asname or alias.name, target + '.' + alias.name)


def _import_aliases(tree, path):
    """Map imported local names in tree to the dotted module bases they bind."""
    module, package = module_name(path), is_package(path)
    aliases = {}
    for node in ast.walk(tree):
        for name, target in _node_import_bindings(node, module, package):
            aliases.setdefault(name, set()).add(target)
    return aliases


def _scope_import_bindings(nodes, module, package):
    """Return {local_name: set_of_targets} bound by imports in the current scope."""
    bindings = {}
    for node in _module_level_nodes(ast.Module(body=list(nodes), type_ignores=[])):
        for name, target in _node_import_bindings(node, module, package):
            bindings.setdefault(name, set()).add(target)
    return bindings


def _merge_import_maps(*maps):
    """Merge {name: set_of_targets} maps by unioning target sets."""
    merged = {}
    for mapping in maps:
        for name, targets in mapping.items():
            merged.setdefault(name, set()).update(targets)
    return merged


def _copy_import_map(mapping):
    return {name: set(targets) for name, targets in mapping.items()}


def _attr_chain(node):
    """Return ['a', 'b', 'c'] for a.b.c, or None when not rooted at a Name."""
    attrs = []
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return [node.id] + attrs[::-1]


def _walk_attr_shadowing(node, shadowed, current_imports, enclosing_imports,
                         aliases, module, package, shadowed_reads,
                         unshadowed_reads):
    """Classify attribute reads on imported aliases as shadowed or unshadowed."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        for name, target in _node_import_bindings(node, module, package):
            current_imports[name] = {target}
        return
    if isinstance(node, ast.Attribute):
        chain = _attr_chain(node)
        if chain and chain[0] in aliases:
            active = (None if chain[0] in shadowed
                      else current_imports.get(chain[0]))
            single_base = (next(iter(active))
                           if active and len(active) == 1 else None)
            for base in aliases[chain[0]]:
                dotted = '.'.join([base] + chain[1:])
                used_module, _, attr_name = dotted.rpartition('.')
                if used_module:
                    target_reads = (unshadowed_reads if base == single_base
                                    else shadowed_reads)
                    target_reads.add((used_module, attr_name))
    if isinstance(node, ast.If):
        _walk_attr_shadowing(node.test, shadowed, current_imports,
                             enclosing_imports, aliases, module, package,
                             shadowed_reads, unshadowed_reads)
        before = _copy_import_map(current_imports)
        body_imports = _copy_import_map(before)
        for stmt in node.body:
            _walk_attr_shadowing(stmt, shadowed, body_imports,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        else_imports = _copy_import_map(before)
        for stmt in node.orelse:
            _walk_attr_shadowing(stmt, shadowed, else_imports,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        current_imports.clear()
        current_imports.update(_merge_import_maps(body_imports, else_imports))
        return
    if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
        if isinstance(node, ast.While):
            _walk_attr_shadowing(node.test, shadowed, current_imports,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        else:
            _walk_attr_shadowing(node.iter, shadowed, current_imports,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
            _walk_attr_shadowing(node.target, shadowed, current_imports,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        before = _copy_import_map(current_imports)
        body_imports = _copy_import_map(before)
        for stmt in node.body:
            _walk_attr_shadowing(stmt, shadowed, body_imports,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        else_imports = _copy_import_map(before)
        for stmt in node.orelse:
            _walk_attr_shadowing(stmt, shadowed, else_imports,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        current_imports.clear()
        current_imports.update(
            _merge_import_maps(before, body_imports, else_imports))
        return
    if isinstance(node, _TRY):
        before = _copy_import_map(current_imports)
        body_imports = _copy_import_map(before)
        for stmt in node.body:
            _walk_attr_shadowing(stmt, shadowed, body_imports,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        handler_maps = []
        for handler in node.handlers:
            if handler.type is not None:
                _walk_attr_shadowing(handler.type, shadowed, before,
                                     enclosing_imports, aliases, module,
                                     package, shadowed_reads, unshadowed_reads)
            h_imports = _merge_import_maps(before, body_imports)
            for stmt in handler.body:
                _walk_attr_shadowing(stmt, shadowed, h_imports,
                                     enclosing_imports, aliases, module,
                                     package, shadowed_reads, unshadowed_reads)
            handler_maps.append(h_imports)
        else_imports = _copy_import_map(body_imports)
        for stmt in node.orelse:
            _walk_attr_shadowing(stmt, shadowed, else_imports,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        merged = _merge_import_maps(
            else_imports if node.orelse else body_imports, *handler_maps)
        for stmt in node.finalbody:
            _walk_attr_shadowing(stmt, shadowed, merged,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        current_imports.clear()
        current_imports.update(merged)
        return
    if _MATCH is not None and isinstance(node, _MATCH):
        _walk_attr_shadowing(node.subject, shadowed, current_imports,
                             enclosing_imports, aliases, module, package,
                             shadowed_reads, unshadowed_reads)
        before = _copy_import_map(current_imports)
        case_maps = [before]
        for case in node.cases:
            c_imports = _copy_import_map(before)
            if case.guard is not None:
                _walk_attr_shadowing(case.guard, shadowed, c_imports,
                                     enclosing_imports, aliases, module,
                                     package, shadowed_reads, unshadowed_reads)
            for stmt in case.body:
                _walk_attr_shadowing(stmt, shadowed, c_imports,
                                     enclosing_imports, aliases, module,
                                     package, shadowed_reads, unshadowed_reads)
            case_maps.append(c_imports)
        current_imports.clear()
        current_imports.update(_merge_import_maps(*case_maps))
        return
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for child in node.decorator_list:
            _walk_attr_shadowing(child, shadowed, current_imports,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        if node.returns is not None:
            _walk_attr_shadowing(node.returns, shadowed, current_imports,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        for child in (*node.args.defaults, *node.args.kw_defaults):
            if child is not None:
                _walk_attr_shadowing(child, shadowed, current_imports,
                                     enclosing_imports, aliases, module,
                                     package, shadowed_reads, unshadowed_reads)
        inner = shadowed | _arg_names(node.args) | _scope_bindings(node.body)
        local_imports = _scope_import_bindings(node.body, module, package)
        body_imports = {k: set(v) for k, v in enclosing_imports.items()
                        if k not in local_imports}
        inner_enclosing = dict(enclosing_imports)
        inner_enclosing.update(local_imports)
        for stmt in node.body:
            _walk_attr_shadowing(stmt, inner, body_imports, inner_enclosing,
                                 aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        return
    if isinstance(node, ast.Lambda):
        for child in (*node.args.defaults, *node.args.kw_defaults):
            if child is not None:
                _walk_attr_shadowing(child, shadowed, current_imports,
                                     enclosing_imports, aliases, module,
                                     package, shadowed_reads, unshadowed_reads)
        inner = shadowed | _arg_names(node.args) | _scope_bindings([node.body])
        _walk_attr_shadowing(node.body, inner, enclosing_imports,
                             enclosing_imports, aliases, module, package,
                             shadowed_reads, unshadowed_reads)
        return
    if isinstance(node, ast.ClassDef):
        for child in (*node.decorator_list, *node.bases):
            _walk_attr_shadowing(child, shadowed, current_imports,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        for kw in node.keywords:
            _walk_attr_shadowing(kw.value, shadowed, current_imports,
                                 enclosing_imports, aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        inner = shadowed | _scope_bindings(node.body)
        local_imports = _scope_import_bindings(node.body, module, package)
        body_imports = {k: set(v) for k, v in enclosing_imports.items()
                        if k not in local_imports}
        inner_enclosing = dict(enclosing_imports)
        inner_enclosing.update(local_imports)
        for stmt in node.body:
            _walk_attr_shadowing(stmt, inner, body_imports, inner_enclosing,
                                 aliases, module, package,
                                 shadowed_reads, unshadowed_reads)
        return
    if isinstance(node, _COMP_NODES):
        _walk_attr_shadowing(node.generators[0].iter, shadowed, current_imports,
                             enclosing_imports, aliases, module, package,
                             shadowed_reads, unshadowed_reads)
        comp_bindings = set()
        for gen in node.generators:
            _collect_target_names(gen.target, comp_bindings)
        inner = shadowed | comp_bindings
        for child in ast.iter_child_nodes(node):
            if child is node.generators[0]:
                for if_node in child.ifs:
                    _walk_attr_shadowing(if_node, inner, current_imports,
                                         enclosing_imports, aliases, module,
                                         package, shadowed_reads,
                                         unshadowed_reads)
            else:
                _walk_attr_shadowing(child, inner, current_imports,
                                     enclosing_imports, aliases, module,
                                     package, shadowed_reads, unshadowed_reads)
        return
    for child in ast.iter_child_nodes(node):
        _walk_attr_shadowing(child, shadowed, current_imports,
                             enclosing_imports, aliases, module, package,
                             shadowed_reads, unshadowed_reads)


def _from_imported_match(tree, module, name):
    """True when (module, name) is explicitly imported by an ImportFrom in tree."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        if not any(alias.name == name for alias in node.names):
            continue
        if node.level == 0:
            if node.module == module:
                return True
        elif not node.module or module == node.module \
                or module.endswith('.' + node.module):
            return True
    return False


def _filter_shadowed_alias_reads(tree, path, used):
    """Exclude attribute reads on imported aliases rebound in their scope."""
    aliases = _import_aliases(tree, path)
    if not aliases:
        return used
    module, package = module_name(path), is_package(path)
    module_shadowed = _scope_bindings(tree.body)
    module_all_imports = _scope_import_bindings(tree.body, module, package)
    current_imports = {}
    shadowed_reads, unshadowed_reads = set(), set()
    for stmt in tree.body:
        _walk_attr_shadowing(stmt, module_shadowed, current_imports,
                             module_all_imports, aliases, module, package,
                             shadowed_reads, unshadowed_reads)
    if not shadowed_reads:
        return used
    return {
        (mod, name)
        for mod, name in used
        if not ((mod, name) in shadowed_reads
                and (mod, name) not in unshadowed_reads
                and not _from_imported_match(tree, mod, name))
    }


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
        target_defined = defined_names(files[target_path]) or set()
        if '__getattr__' in target_defined \
                or _has_module_level_star_import(tree) \
                or _has_module_level_getattr_hook(tree):
            suppressed[module] = True  # A name may be bound dynamically.
            continue
        suppressed[module] = False
        defined[module] = target_defined
    findings = []
    for path in sorted(str_paths):
        if path in unparsable_set:
            continue
        used = used_names(path, files[path])
        if used is None:
            continue
        importer_tree = parse(files[path], path)
        if importer_tree is not None:
            used = _filter_shadowed_alias_reads(importer_tree, path, used)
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
