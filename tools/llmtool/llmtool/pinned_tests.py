"""#3662: deterministic discovery of test modules pinning changed definitions.

Given a base and a result head revision, this module finds every top-level
function, class/type definition, method, and module-level value whose AST
definition changed, was added, or was removed between the two revisions, and
returns the result-head unittest modules (classified by ``TestProfile``) that
reference any of those changed names.

The core function :func:`find_pinned_tests` is pure apart from an injected
repository reader and clock/deadline. Results are either complete or explicitly
marked incomplete with :data:`PINNED_TESTS_INCOMPLETE`; no partial list is ever
presented as complete, and nothing is bounded by a count.
"""

from __future__ import annotations

import ast
import copy
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import read_scope_advice, test_profile

PINNED_TESTS_INCOMPLETE = 'PINNED_TESTS_INCOMPLETE'
DEFAULT_SEARCH_DEADLINE_SECONDS = read_scope_advice.PRECISE_SEARCH_MAX_SECONDS

_MODULE = re.compile(r'test_[a-z0-9_]{1,80}\Z')
_REV = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,199}\Z')
_DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[3]
_TRY_TYPES = tuple(t for t in (ast.Try, getattr(ast, 'TryStar', None)) if t is not None)


@dataclass(frozen=True)
class PinnedTestsResult:
    """Result of pinned-test discovery for a (base, head) pair."""

    modules: tuple[str, ...]
    paths: tuple[str, ...]
    complete: bool
    code: Optional[str] = None


def _incomplete() -> PinnedTestsResult:
    return PinnedTestsResult(
        modules=(),
        paths=(),
        complete=False,
        code=PINNED_TESTS_INCOMPLETE,
    )


def _valid_profile(profile):
    if profile is None:
        try:
            profile = test_profile.default_profile()
        except Exception:
            return None
    if type(profile) is not test_profile.TestProfile or not profile.entries:
        return None
    for pattern, kind in profile.entries:
        if (type(pattern) is not re.Pattern or
                not isinstance(pattern.pattern, str) or
                not isinstance(kind, str) or kind not in ('unittest', 'script')):
            return None
    return profile


def _module_stem(profile, path: str) -> Optional[str]:
    if type(path) is not str or profile.kind_for(path) != 'unittest':
        return None
    name = path.rsplit('/', 1)[-1]
    if not name.endswith('.py') or _MODULE.fullmatch(name[:-3]) is None:
        return None
    return name[:-3]


def _target_names(target) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names = []
        for elt in target.elts:
            names.extend(_target_names(elt))
        return names
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    if isinstance(target, (ast.Attribute, ast.Subscript)):
        return _target_names(target.value)
    return []


def _named_exprs(node) -> list[tuple[str, str]]:
    """Collect (name, ast_dump) for walrus bindings outside nested scopes."""
    if node is None:
        return []
    found: list[tuple[str, str]] = []
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(cur, ast.NamedExpr) and isinstance(cur.target, ast.Name):
            found.append((cur.target.id, ast.dump(cur)))
        for child in ast.iter_child_nodes(cur):
            stack.append(child)
    return found


def _is_dunder(name: str) -> bool:
    return len(name) >= 4 and name.startswith('__') and name.endswith('__')


def _class_own_dump(node: ast.ClassDef) -> str:
    """Canonical AST dump of a class excluding non-dunder method definitions."""
    clone = copy.copy(node)
    kept_body = []
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _is_dunder(item.name):
                kept_body.append(item)
        elif not isinstance(item, ast.ClassDef):
            kept_body.append(item)
    clone.body = kept_body
    return ast.dump(clone)


def _extract_definitions(tree: ast.Module) -> dict[tuple[Optional[str], str], tuple[str, ...]]:
    """Map (owner_class, name) definitions in a module to canonical AST tuples."""
    collected: dict[tuple[Optional[str], str], list[str]] = {}
    expr_mutations: dict[str, list[str]] = {}

    def add(owner: Optional[str], name: str, dump: str) -> None:
        collected.setdefault((owner, name), []).append(dump)

    def ctx_dump(context: tuple[str, ...], dump: str) -> str:
        return f"{'|'.join(context)}|{dump}" if context else dump

    def walk_class(cls_node: ast.ClassDef, context: tuple[str, ...], prefix: Optional[str] = None) -> None:
        qual = f'{prefix}.{cls_node.name}' if prefix else cls_node.name
        add(prefix, cls_node.name, ctx_dump(context, _class_own_dump(cls_node)))
        for item in cls_node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add(qual, item.name, ctx_dump(context, ast.dump(item)))
            elif isinstance(item, ast.ClassDef):
                walk_class(item, context, qual)

    def walk_stmts(stmts, context: tuple[str, ...] = ()) -> None:
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add(None, stmt.name, ctx_dump(context, ast.dump(stmt)))
            elif isinstance(stmt, ast.ClassDef):
                walk_class(stmt, context)
            elif isinstance(stmt, ast.Assign):
                dump = ctx_dump(context, ast.dump(stmt))
                for target in stmt.targets:
                    for name in _target_names(target):
                        add(None, name, dump)
                for name, ndump in _named_exprs(stmt.value):
                    add(None, name, ctx_dump(context, ndump))
            elif isinstance(stmt, ast.AnnAssign):
                dump = ctx_dump(context, ast.dump(stmt))
                for name in _target_names(stmt.target):
                    add(None, name, dump)
                for name, ndump in _named_exprs(stmt.value):
                    add(None, name, ctx_dump(context, ndump))
            elif isinstance(stmt, ast.AugAssign):
                dump = ctx_dump(context, ast.dump(stmt))
                for name in _target_names(stmt.target):
                    add(None, name, dump)
                for name, ndump in _named_exprs(stmt.value):
                    add(None, name, ctx_dump(context, ndump))
            elif isinstance(stmt, ast.Delete):
                dump = ctx_dump(context, ast.dump(stmt))
                for target in stmt.targets:
                    for name in _target_names(target):
                        add(None, name, dump)
            elif isinstance(stmt, ast.If):
                test_dump = ast.dump(stmt.test)
                for name, ndump in _named_exprs(stmt.test):
                    add(None, name, ctx_dump(context, ndump))
                walk_stmts(stmt.body, context + (f'if:{test_dump}',))
                walk_stmts(stmt.orelse, context + (f'else:{test_dump}',))
            elif isinstance(stmt, _TRY_TYPES):
                walk_stmts(stmt.body, context + ('try',))
                for handler in stmt.handlers:
                    htype = ast.dump(handler.type) if handler.type is not None else '*'
                    hctx = context + (f'except:{htype}:{handler.name or ""}',)
                    if handler.name:
                        add(None, handler.name, '|'.join(hctx))
                    walk_stmts(handler.body, hctx)
                walk_stmts(stmt.orelse, context + ('try-else',))
                walk_stmts(stmt.finalbody, context + ('finally',))
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                items_dump = '|'.join(ast.dump(item) for item in stmt.items)
                for item in stmt.items:
                    for name, ndump in _named_exprs(item.context_expr):
                        add(None, name, ctx_dump(context, ndump))
                    if item.optional_vars is not None:
                        for name in _target_names(item.optional_vars):
                            add(None, name, ctx_dump(context, f'with:{ast.dump(item)}'))
                walk_stmts(stmt.body, context + (f'with:{items_dump}',))
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                iter_dump = f'{ast.dump(stmt.target)}:{ast.dump(stmt.iter)}'
                for name, ndump in _named_exprs(stmt.iter):
                    add(None, name, ctx_dump(context, ndump))
                for name in _target_names(stmt.target):
                    add(None, name, ctx_dump(context, f'for:{iter_dump}'))
                walk_stmts(stmt.body, context + (f'for:{iter_dump}',))
                walk_stmts(stmt.orelse, context + (f'for-else:{iter_dump}',))
            elif isinstance(stmt, ast.While):
                test_dump = ast.dump(stmt.test)
                for name, ndump in _named_exprs(stmt.test):
                    add(None, name, ctx_dump(context, ndump))
                walk_stmts(stmt.body, context + (f'while:{test_dump}',))
                walk_stmts(stmt.orelse, context + (f'while-else:{test_dump}',))
            elif hasattr(ast, 'Match') and isinstance(stmt, ast.Match):
                subj = ast.dump(stmt.subject)
                for name, ndump in _named_exprs(stmt.subject):
                    add(None, name, ctx_dump(context, ndump))
                for case in stmt.cases:
                    guard = ast.dump(case.guard) if case.guard is not None else ''
                    walk_stmts(case.body, context + (f'match:{subj}:{ast.dump(case.pattern)}:{guard}',))
            elif isinstance(stmt, ast.Expr):
                for name, ndump in _named_exprs(stmt.value):
                    add(None, name, ctx_dump(context, ndump))
                if isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Attribute):
                    for name in _target_names(stmt.value.func.value):
                        expr_mutations.setdefault(name, []).append(ctx_dump(context, ast.dump(stmt)))

    walk_stmts(tree.body)
    for name, dumps in expr_mutations.items():
        if (None, name) in collected:
            collected[(None, name)].extend(dumps)
    return {key: tuple(dumps) for key, dumps in collected.items()}


def _changed_defs_for_source(
    base_src: Optional[str],
    head_src: Optional[str],
    path: str,
) -> set[tuple[Optional[str], str]]:
    """Return (owner_class, name) definitions differing between base_src and head_src.

    Raises SyntaxError or ValueError if a non-None source cannot be parsed.
    """
    base_defs: dict[tuple[Optional[str], str], tuple[str, ...]] = {}
    head_defs: dict[tuple[Optional[str], str], tuple[str, ...]] = {}
    if base_src is not None:
        base_defs = _extract_definitions(ast.parse(base_src, filename=path))
    if head_src is not None:
        head_defs = _extract_definitions(ast.parse(head_src, filename=path))
    changed: set[tuple[Optional[str], str]] = set()
    for key in set(base_defs) | set(head_defs):
        if base_defs.get(key) != head_defs.get(key):
            changed.add(key)
    return changed


def _module_aliases_for_path(path: str) -> tuple[str, ...]:
    """Return dotted Python module names that can refer to repository file path."""
    if not path.endswith('.py'):
        return ()
    parts = path[:-3].split('/')
    if parts and parts[-1] == '__init__':
        parts = parts[:-1]
    if not parts:
        return ()
    return tuple('.'.join(parts[i:]) for i in range(len(parts)))


def _resolve_import_from(test_path: str, module: Optional[str], level: int) -> Optional[str]:
    if level == 0:
        return module
    pkg_parts = test_path.rsplit('/', 1)[0].split('/') if '/' in test_path else []
    up = level - 1
    if up > len(pkg_parts):
        return None
    base_parts = pkg_parts[:len(pkg_parts) - up] if up else pkg_parts
    if module:
        return '.'.join([*base_parts, *module.split('.')])
    return '.'.join(base_parts) if base_parts else None


def _attr_chain(node: ast.AST) -> Optional[list[str]]:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return parts
    return None


def _test_references_changed(
    test_src: str,
    test_path: str,
    changed_by_path: dict[str, set[tuple[Optional[str], str]]],
    alias_to_paths: dict[str, set[str]],
) -> bool:
    """Return True iff test_src AST references any changed definition."""
    try:
        tree = ast.parse(test_src, filename=test_path)
    except (SyntaxError, ValueError):
        return False

    # Local name -> set of (prod_path, imported_symbol_name)
    sym_bindings: dict[str, set[tuple[str, str]]] = {}
    # Local name -> set of dotted module prefixes
    mod_bindings: dict[str, set[str]] = {}
    star_paths: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    mod_bindings.setdefault(alias.asname, set()).add(alias.name)
                else:
                    top = alias.name.split('.', 1)[0]
                    mod_bindings.setdefault(top, set()).add(top)
        elif isinstance(node, ast.ImportFrom):
            base_mod = _resolve_import_from(test_path, node.module, node.level)
            if not base_mod:
                continue
            for alias in node.names:
                if alias.name == '*':
                    star_paths.update(alias_to_paths.get(base_mod, ()))
                    continue
                local = alias.asname or alias.name
                for prod_path in alias_to_paths.get(base_mod, ()):
                    sym_bindings.setdefault(local, set()).add((prod_path, alias.name))
                sub_mod = f'{base_mod}.{alias.name}'
                if sub_mod in alias_to_paths:
                    mod_bindings.setdefault(local, set()).add(sub_mod)

    used_names: set[str] = set()
    used_attrs: set[str] = set()
    attr_chains: list[list[str]] = []
    str_constants: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.Name):
            used_names.add(node.id)
        elif isinstance(node, ast.Attribute):
            used_attrs.add(node.attr)
            chain = _attr_chain(node)
            if chain is not None:
                attr_chains.append(chain)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            str_constants.add(node.value)

    def matches_def(prod_path: str, sym: str) -> bool:
        defs = changed_by_path.get(prod_path, ())
        if (None, sym) in defs:
            return True
        return any(
            owner == sym and (method in used_attrs or method in str_constants)
            for owner, method in defs
            if owner is not None
        )

    def matches_mod_obj(prod_path: str, sym: str) -> bool:
        defs = changed_by_path.get(prod_path, ())
        if (None, sym) in defs:
            return True
        return any(
            owner == sym and (method in used_attrs or method in str_constants)
            for owner, method in defs
            if owner is not None
        )

    # 1. Direct symbol imports (from prod import fn [as alias], or from prod import Widget)
    for local_name in used_names:
        for prod_path, sym in sym_bindings.get(local_name, ()):
            if matches_def(prod_path, sym):
                return True

    # 2. Star imports (from prod import *)
    for prod_path in star_paths:
        for owner, name in changed_by_path.get(prod_path, ()):
            if owner is None and name in used_names:
                return True
            if owner is not None and owner in used_names and name in used_attrs:
                return True

    # 3. Module imports accessed via attribute chains (import prod; prod.fn() or llmtool.prod.fn())
    for chain in attr_chains:
        prefixes = mod_bindings.get(chain[0])
        if not prefixes:
            continue
        for prefix in prefixes:
            # Reconstruct module path up to each attribute segment
            for split_idx in range(1, len(chain)):
                mod_name = '.'.join([prefix, *chain[1:split_idx]])
                for prod_path in alias_to_paths.get(mod_name, ()):
                    if matches_mod_obj(prod_path, chain[split_idx]):
                        return True

    # 4. Dynamic attribute / mock.patch.object(mod, 'sym') on a bound module
    for local_name in used_names:
        for mod_name in mod_bindings.get(local_name, ()):
            for prod_path in alias_to_paths.get(mod_name, ()):
                for owner, name in changed_by_path.get(prod_path, ()):
                    if name in str_constants and (owner is None or owner in used_attrs or owner in str_constants):
                        return True

    # 5. Dotted string targets like unittest.mock.patch('llmtool.prod.fn')
    for text in str_constants:
        if '.' not in text:
            continue
        parts = text.split('.')
        mod_2 = '.'.join(parts[:-1])
        for prod_path in alias_to_paths.get(mod_2, ()):
            if (None, parts[-1]) in changed_by_path.get(prod_path, ()):
                return True
        if len(parts) >= 3:
            mod_3 = '.'.join(parts[:-2])
            for prod_path in alias_to_paths.get(mod_3, ()):
                if (parts[-2], parts[-1]) in changed_by_path.get(prod_path, ()):
                    return True

    return False


def find_pinned_tests(
    base: str,
    head: str,
    reader,
    *,
    profile=None,
    deadline: Optional[float] = None,
    now=None,
) -> PinnedTestsResult:
    """Return result-head test modules referencing definitions changed from base to head."""
    now_fn = time.monotonic if now is None else now
    end_time = now_fn() + DEFAULT_SEARCH_DEADLINE_SECONDS if deadline is None else deadline

    if type(base) is not str or not base or type(head) is not str or not head:
        return _incomplete()
    valid_profile = _valid_profile(profile)
    if valid_profile is None:
        return _incomplete()

    def timed_out() -> bool:
        return now_fn() >= end_time

    if timed_out():
        return _incomplete()

    try:
        if hasattr(reader, 'changed_files'):
            candidates = sorted(set(reader.changed_files(base, head)))
        else:
            candidates = sorted(set(reader.list_files(base)) | set(reader.list_files(head)))
    except Exception:
        return _incomplete()

    if timed_out():
        return _incomplete()

    changed_by_path: dict[str, set[tuple[Optional[str], str]]] = {}
    for path in candidates:
        if timed_out():
            return _incomplete()
        if type(path) is not str or not path.endswith('.py'):
            continue
        if valid_profile.kind_for(path) is not None:
            continue
        try:
            base_src = reader.read_file(base, path)
            head_src = reader.read_file(head, path)
        except Exception:
            return _incomplete()
        if base_src == head_src:
            continue
        try:
            defs = _changed_defs_for_source(base_src, head_src, path)
        except (SyntaxError, ValueError):
            return _incomplete()
        if defs:
            changed_by_path[path] = defs

    if timed_out():
        return _incomplete()

    if not changed_by_path:
        return PinnedTestsResult(modules=(), paths=(), complete=True, code=None)

    alias_to_paths: dict[str, set[str]] = {}
    for prod_path in changed_by_path:
        for alias in _module_aliases_for_path(prod_path):
            alias_to_paths.setdefault(alias, set()).add(prod_path)

    try:
        head_files = sorted(set(reader.list_files(head)))
    except Exception:
        return _incomplete()

    if timed_out():
        return _incomplete()

    test_entries = []
    for path in head_files:
        stem = _module_stem(valid_profile, path)
        if stem is not None:
            test_entries.append((stem, path))

    if not test_entries:
        return PinnedTestsResult(modules=(), paths=(), complete=True, code=None)

    matched_stems: set[str] = set()
    matched_paths: set[str] = set()
    for stem, path in test_entries:
        if timed_out():
            return _incomplete()
        try:
            test_src = reader.read_file(head, path)
        except Exception:
            return _incomplete()
        if test_src is not None and _test_references_changed(test_src, path, changed_by_path, alias_to_paths):
            matched_stems.add(stem)
            matched_paths.add(path)

    if timed_out():
        return _incomplete()

    return PinnedTestsResult(
        modules=tuple(sorted(matched_stems)),
        paths=tuple(sorted(matched_paths)),
        complete=True,
        code=None,
    )


class GitRepoReader:
    """Repository content reader backed by git commands on a local checkout."""

    def __init__(self, root):
        self.root = str(root)

    def _run_git(self, args: list[str], *, text: bool = True):
        return subprocess.run(
            ['git', '-C', self.root, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
            text=text,
        )

    def _check_rev(self, rev: str) -> None:
        if type(rev) is not str or _REV.fullmatch(rev) is None:
            raise ValueError('invalid revision')

    def list_files(self, rev: str) -> list[str]:
        self._check_rev(rev)
        res = self._run_git(['ls-tree', '-r', '-z', '--name-only', rev], text=False)
        if res.returncode != 0:
            raise OSError('git ls-tree failed')
        return [
            name for name in res.stdout.decode('utf-8', 'surrogateescape').split('\0')
            if name
        ]

    def changed_files(self, base: str, head: str) -> list[str]:
        self._check_rev(base)
        self._check_rev(head)
        res = self._run_git(['diff', '--name-only', '-z', base, head], text=False)
        if res.returncode != 0:
            raise OSError('git diff failed')
        return [
            name for name in res.stdout.decode('utf-8', 'surrogateescape').split('\0')
            if name
        ]

    def read_file(self, rev: str, path: str) -> Optional[str]:
        self._check_rev(rev)
        if type(path) is not str or not path or path.startswith('/') or '..' in path.split('/'):
            raise ValueError('invalid path')
        exists = self._run_git(['cat-file', '-e', f'{rev}:{path}'], text=False)
        if exists.returncode != 0:
            return None
        res = self._run_git(['show', f'{rev}:{path}'], text=False)
        if res.returncode != 0:
            raise OSError('git show failed')
        return res.stdout.decode('utf-8')


def pinned_tests_for_repo(
    base: str,
    head: str,
    *,
    root=None,
    profile=None,
    deadline: Optional[float] = None,
    now=None,
) -> PinnedTestsResult:
    """Discover pinned test modules in a local git repository."""
    repo_root = _DEFAULT_REPO_ROOT if root is None else root
    return find_pinned_tests(
        base,
        head,
        GitRepoReader(repo_root),
        profile=profile,
        deadline=deadline,
        now=now,
    )
