"""Derive the Task status index fingerprint from the package AST (#4120).

The fingerprint covers the Python source files that reading and validating a
Task record and building an index entry actually run, derived directly from the
code rather than kept as a hand-written module list. If derivation fails for
any reason, the fingerprint falls back to main's whole-package hash over every
top-level ``*.py`` file so doubt can only trigger a rebuild.
"""

import ast
import hashlib
import os
from pathlib import Path

# Root entry points for reading/validating a Task record and building an index
# entry. Every other covered module is discovered from these via AST analysis.
_ROOT_SPECS = (
    ('task_index.py', None),
    ('task_index_fingerprint.py', None),
    ('task_store.py', 'TaskStore.get'),
)

_BLOCK_ATTRS = ('body', 'orelse', 'handlers', 'finalbody', 'cases')


def _package_dir(package=None):
    return Path(__file__).resolve().parent if package is None else Path(package).resolve()


def _hash_sources(package, paths):
    """Deterministically hash relative POSIX names and raw bytes of ``paths``."""
    digest = hashlib.sha256()
    for source in sorted(paths, key=lambda item: item.relative_to(package).as_posix()):
        name = source.relative_to(package).as_posix().encode('utf-8')
        contents = source.read_bytes()
        digest.update(len(name).to_bytes(4, 'big'))
        digest.update(name)
        digest.update(len(contents).to_bytes(8, 'big'))
        digest.update(contents)
    return digest.hexdigest()


def whole_package_fingerprint(package=None):
    """Main's whole-package fingerprint over every top-level ``*.py`` file."""
    pkg = _package_dir(package)
    return _hash_sources(pkg, pkg.glob('*.py'))


def _all_python_in_package(package):
    """Every ``*.py`` file of the package, subfolders included."""
    return [path for path in package.rglob('*.py') if path.is_file()]


def _all_sources_hash(package):
    """Hash names and contents of every Python file of the package."""
    return _hash_sources(package, _all_python_in_package(package))


def _kept_modules(package, kept):
    """Validated package-relative module names from an index extra part, or None."""
    if type(kept) is not dict or set(kept) != {'hash', 'modules'}:
        return None
    kept_hash = kept.get('hash')
    modules = kept.get('modules')
    if type(kept_hash) is not str or type(modules) is not list or not modules:
        return None
    pkg_resolved = package.resolve()
    names = []
    for name in modules:
        if type(name) is not str or not name or '\\' in name:
            return None
        parts = name.split('/')
        if any(part in ('', '.', '..') for part in parts):
            return None
        rel = Path(name)
        if rel.is_absolute() or rel.suffix != '.py':
            return None
        try:
            resolved = (package / rel).resolve()
        except Exception:
            return None
        if resolved != pkg_resolved and pkg_resolved not in resolved.parents:
            return None
        if not resolved.is_file():
            return None
        names.append(name)
    if len(set(names)) != len(names):
        return None
    if any(root_rel not in names for root_rel, _ in _ROOT_SPECS):
        return None
    return tuple(sorted(names))


def _resolve_module_file(package, parts):
    """Resolve package-relative module ``parts`` to a relative POSIX ``.py`` path."""
    if not parts:
        return None
    if any(not part or part in ('.', '..') for part in parts):
        return None
    module_path = package.joinpath(*parts).with_suffix('.py')
    if module_path.is_file():
        return module_path.relative_to(package).as_posix()
    init_path = package.joinpath(*parts, '__init__.py')
    if init_path.is_file():
        return init_path.relative_to(package).as_posix()
    return None


def _parent_inits(package, parts):
    """Relative POSIX paths of existing parent ``__init__.py`` files."""
    found = []
    for index in range(1, len(parts)):
        init_path = package.joinpath(*parts[:index], '__init__.py')
        if init_path.is_file():
            found.append(init_path.relative_to(package).as_posix())
    return found


def _current_package_parts(rel_path):
    """Package tuple containing ``rel_path`` (relative to package root)."""
    parts = Path(rel_path).parts
    return parts[:-1]


def _resolve_import_node(package, package_name, rel_path, node):
    """Return ``(module_files, symbol_bindings)`` for one Import/ImportFrom node.

    ``module_files`` is a set of relative POSIX ``.py`` paths inside ``package``.
    ``symbol_bindings`` maps local bound names to ``(target_rel, symbol_or_None)``.
    """
    files = set()
    bindings = {}
    if isinstance(node, ast.Import):
        for alias in node.names:
            parts = alias.name.split('.')
            if parts[0] != package_name:
                continue
            target_parts = tuple(parts[1:])
            if not target_parts:
                init_file = package / '__init__.py'
                if init_file.is_file():
                    rel = init_file.relative_to(package).as_posix()
                    files.add(rel)
                    local = alias.asname or parts[0]
                    bindings[local] = (rel, None)
                continue
            files.update(_parent_inits(package, target_parts))
            resolved = _resolve_module_file(package, target_parts)
            if resolved is not None:
                files.add(resolved)
                if alias.asname:
                    bindings[alias.asname] = (resolved, None)
                elif len(target_parts) == 1:
                    bindings[target_parts[0]] = (resolved, None)
        return files, bindings

    if isinstance(node, ast.ImportFrom):
        if node.level > 0:
            pkg_parts = _current_package_parts(rel_path)
            ascend = node.level - 1
            if ascend > len(pkg_parts):
                return files, bindings
            base = pkg_parts[:len(pkg_parts) - ascend]
            mod_parts = tuple(node.module.split('.')) if node.module else ()
            target_base = base + mod_parts
        else:
            if not node.module:
                return files, bindings
            parts = node.module.split('.')
            if parts[0] != package_name:
                return files, bindings
            target_base = tuple(parts[1:])

        files.update(_parent_inits(package, target_base))
        base_file = _resolve_module_file(package, target_base)
        if base_file is not None:
            files.add(base_file)
        for alias in node.names:
            if alias.name == '*':
                continue
            sub_parts = target_base + (alias.name,)
            sub_file = _resolve_module_file(package, sub_parts)
            local = alias.asname or alias.name
            if sub_file is not None:
                files.update(_parent_inits(package, sub_parts))
                files.add(sub_file)
                bindings[local] = (sub_file, None)
            elif base_file is not None:
                bindings[local] = (base_file, alias.name)
    return files, bindings


def _iter_import_nodes(nodes, *, descend_functions):
    """Yield ``ast.Import`` / ``ast.ImportFrom`` nodes from statement list."""
    stack = list(nodes)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if descend_functions:
                stack.extend(node.body)
            continue
        if isinstance(node, ast.ClassDef):
            stack.extend(node.body)
            continue
        if isinstance(node, ast.ExceptHandler):
            stack.extend(node.body)
            continue
        for attr in _BLOCK_ATTRS:
            children = getattr(node, attr, None)
            if isinstance(children, list):
                for child in children:
                    if isinstance(child, ast.AST):
                        stack.append(child)


def _parse_module(package, package_name, rel_path, cache):
    """Parse and index one module's top-level defs, class methods and imports."""
    if rel_path in cache:
        return cache[rel_path]
    path = package / rel_path
    source = path.read_text(encoding='utf-8')
    tree = ast.parse(source, filename=str(path))
    defs = {}
    classes = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defs[node.name] = node
        elif isinstance(node, ast.ClassDef):
            defs[node.name] = node
            methods = {}
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    methods[item.name] = item
            classes[node.name] = (node, methods)
    top_files = set()
    top_bindings = {}
    for imp in _iter_import_nodes(tree.body, descend_functions=False):
        files, bindings = _resolve_import_node(package, package_name, rel_path, imp)
        top_files.update(files)
        top_bindings.update(bindings)
    info = {
        'tree': tree,
        'defs': defs,
        'classes': classes,
        'top_files': top_files,
        'top_bindings': top_bindings,
    }
    cache[rel_path] = info
    return info


def covered_modules(package=None):
    """Return the frozenset of package-relative POSIX ``.py`` paths covered.

    Raises on any unreadable, missing, or unparseable source file so callers
    can fail closed to ``whole_package_fingerprint()``.
    """
    pkg = _package_dir(package)
    if not pkg.is_dir():
        raise FileNotFoundError(f'package directory not found: {pkg}')
    package_name = pkg.name
    cache = {}
    covered = set()
    top_walked = set()
    visited_symbols = set()
    module_queue = []
    symbol_queue = []

    def enqueue_module(rel_path):
        if rel_path not in covered:
            covered.add(rel_path)
            module_queue.append(rel_path)

    def enqueue_symbol(rel_path, symbol):
        enqueue_module(rel_path)
        key = (rel_path, symbol)
        if key not in visited_symbols:
            visited_symbols.add(key)
            symbol_queue.append(key)

    for root_rel, root_symbol in _ROOT_SPECS:
        if not (pkg / root_rel).is_file():
            raise FileNotFoundError(f'root module not found: {root_rel}')
        if root_symbol is not None:
            root_info = _parse_module(pkg, package_name, root_rel, cache)
            if '.' in root_symbol:
                cls_name, meth_name = root_symbol.split('.', 1)
                cls_entry = root_info['classes'].get(cls_name)
                if cls_entry is None or meth_name not in cls_entry[1]:
                    raise RuntimeError(f'root symbol not found: {root_rel}:{root_symbol}')
            elif root_symbol not in root_info['defs']:
                raise RuntimeError(f'root symbol not found: {root_rel}:{root_symbol}')
        enqueue_symbol(root_rel, root_symbol)

    def scan_node(rel_path, info, node, current_class=None):
        bindings = dict(info['top_bindings'])
        for sub in ast.walk(node):
            if isinstance(sub, (ast.Import, ast.ImportFrom)):
                files, local = _resolve_import_node(pkg, package_name, rel_path, sub)
                for target_rel in files:
                    enqueue_module(target_rel)
                bindings.update(local)
                for target_rel, sym in local.values():
                    if sym is not None:
                        enqueue_symbol(target_rel, sym)
        for sub in ast.walk(node):
            if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name):
                base_name = sub.value.id
                if current_class and base_name in ('self', 'cls'):
                    cls_entry = info['classes'].get(current_class)
                    if cls_entry is not None and sub.attr in cls_entry[1]:
                        enqueue_symbol(rel_path, f'{current_class}.{sub.attr}')
                elif base_name in bindings:
                    target_rel, target_sym = bindings[base_name]
                    if target_sym is None:
                        enqueue_symbol(target_rel, sub.attr)
            elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                name = sub.id
                if name in info['defs']:
                    enqueue_symbol(rel_path, name)
                if name in bindings:
                    target_rel, target_sym = bindings[name]
                    if target_sym is not None:
                        enqueue_symbol(target_rel, target_sym)

    while module_queue or symbol_queue:
        while module_queue:
            rel_path = module_queue.pop()
            if rel_path in top_walked:
                continue
            top_walked.add(rel_path)
            info = _parse_module(pkg, package_name, rel_path, cache)
            for target_rel in info['top_files']:
                enqueue_module(target_rel)

        while symbol_queue:
            rel_path, symbol = symbol_queue.pop()
            info = _parse_module(pkg, package_name, rel_path, cache)
            if symbol is None:
                scan_node(rel_path, info, info['tree'])
            elif '.' in symbol:
                cls_name, meth_name = symbol.split('.', 1)
                cls_entry = info['classes'].get(cls_name)
                if cls_entry is not None:
                    meth_node = cls_entry[1].get(meth_name)
                    if meth_node is not None:
                        scan_node(rel_path, info, meth_node, current_class=cls_name)
            else:
                def_node = info['defs'].get(symbol)
                if def_node is not None:
                    cls_name = symbol if symbol in info['classes'] else None
                    scan_node(rel_path, info, def_node, current_class=cls_name)

    if not covered or any(root_rel not in covered for root_rel, _ in _ROOT_SPECS):
        raise RuntimeError('derived covered module set is incomplete')
    return frozenset(covered)


# Per-process cache: resolved package path -> (covered modules, stat signature,
# fingerprint, (all-sources hash, sorted modules)). Keyed by the covered files'
# stat signatures so an unchanged set is never parsed again, while any
# covered-file change recomputes it. Nothing survives the process.
_FINGERPRINT_CACHE = {}


def _stat_signature(package, covered):
    """Deterministic stat signature of ``covered`` without parsing any file."""
    signature = []
    for rel in sorted(covered):
        info = os.stat(package / rel, follow_symlinks=False)
        signature.append((rel, info.st_dev, info.st_ino, info.st_size,
                          info.st_mtime_ns, info.st_ctime_ns))
    return tuple(signature)


def validator_fingerprint(package=None, kept=None):
    """Hash the derived covered modules, or fall back to whole-package hash.

    Within one process the fingerprint is reused for an unchanged covered set:
    later calls compare only the stat signature and do not parse the sources.
    ``kept`` is an optional index extra part ``{'hash', 'modules'}``: when the
    hash of every package Python file matches, its module list is used without
    parsing; otherwise the list is derived as usual.
    """
    pkg = _package_dir(package)
    cache_key = str(pkg)
    cached = _FINGERPRINT_CACHE.get(cache_key)
    if cached is not None:
        try:
            if _stat_signature(pkg, cached[0]) == cached[1]:
                return cached[2]
        except Exception:
            pass
    try:
        hint = None
        if kept is not None:
            kept_hash = kept.get('hash') if type(kept) is dict else None
            modules = _kept_modules(pkg, kept)
            if modules is not None:
                try:
                    current_hash = _all_sources_hash(pkg)
                except Exception:
                    current_hash = None
                if current_hash is not None and current_hash == kept_hash:
                    hint = (current_hash, modules)
        if hint is None:
            try:
                hash_before = _all_sources_hash(pkg)
            except Exception:
                hash_before = None
            modules = tuple(sorted(covered_modules(pkg)))
            if hash_before is not None:
                try:
                    hash_after = _all_sources_hash(pkg)
                except Exception:
                    hash_after = None
                if hash_before == hash_after:
                    hint = (hash_before, modules)
        before = _stat_signature(pkg, modules)
        fingerprint = _hash_sources(pkg, (pkg / rel for rel in modules))
        if before == _stat_signature(pkg, modules):
            _FINGERPRINT_CACHE[cache_key] = (
                frozenset(modules), before, fingerprint, hint)
        else:
            _FINGERPRINT_CACHE.pop(cache_key, None)
        return fingerprint
    except Exception:
        _FINGERPRINT_CACHE.pop(cache_key, None)
        return whole_package_fingerprint(pkg)


def index_hint(package=None, fingerprint=None):
    """The `{'hash', 'modules'}` extra part for the current package, or None.

    Returned only when this process has a successful, still-current fingerprint
    derivation for ``package`` (matching ``fingerprint`` when given).
    """
    pkg = _package_dir(package)
    cached = _FINGERPRINT_CACHE.get(str(pkg))
    if cached is None or len(cached) < 4 or cached[3] is None:
        return None
    modules, signature, cached_fingerprint, hint = cached[0], cached[1], cached[2], cached[3]
    if fingerprint is not None and cached_fingerprint != fingerprint:
        return None
    try:
        if _stat_signature(pkg, modules) != signature:
            return None
    except Exception:
        return None
    all_hash, module_names = hint
    return {'hash': all_hash, 'modules': list(module_names)}
