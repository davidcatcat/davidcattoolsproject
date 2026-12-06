"""#3662: deterministic discovery of test modules pinning changed definitions.

Given two repository revisions (``base`` and ``head``) and an injected reader,
:func:`find_pinned_tests` finds every test module present at ``head`` and
classified as ``unittest`` by the active :class:`~llmtool.test_profile.TestProfile`
that references a changed function, method, type definition, or module-level
value (including added and removed names, excluding unchanged definitions).

Method matching binds attributes to the imported type or its instance (F1),
unparseable result-head test modules mark the result incomplete (F2), and
repository reads run under a shared deadline where each Git command receives
only the remaining time (F3).
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
import re
import subprocess
import time

from . import read_scope_advice, test_profile

PINNED_TESTS_INCOMPLETE = 'PINNED_TESTS_INCOMPLETE'
_MODULE = re.compile(r'test_[a-z0-9_]{1,80}\Z')


@dataclass(frozen=True)
class PinnedTestsResult:
    """Result of pinned-test discovery for one (base, head) pair."""

    modules: tuple[str, ...]
    complete: bool
    code: str | None = None


class PinnedTestsIncompleteError(Exception):
    """Raised when repository inspection fails, cannot parse, or hits deadline."""


class GitRepoReader:
    """Git-backed repository reader bounded by a single shared search deadline."""

    def __init__(
        self,
        root,
        *,
        deadline: float | None = None,
        monotonic=time.monotonic,
        runner=None,
        call_timeout_cap: float = read_scope_advice.PRECISE_CALL_TIMEOUT_SECONDS,
    ):
        self._root = str(root)
        self._deadline = deadline
        self._monotonic = monotonic
        self._run = runner or subprocess.run
        self._call_timeout_cap = call_timeout_cap
        self._files_cache: dict[str, set[str]] = {}

    def _remaining_timeout(self) -> float:
        if self._deadline is None:
            return float(self._call_timeout_cap)
        remaining = self._deadline - self._monotonic()
        if remaining <= 0:
            raise PinnedTestsIncompleteError('deadline reached')
        return min(float(self._call_timeout_cap), remaining)

    def _git(self, *args: str):
        timeout = self._remaining_timeout()
        try:
            result = self._run(
                ['git', '-C', self._root, *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=False,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise PinnedTestsIncompleteError(str(exc)) from exc
        if self._deadline is not None and self._monotonic() >= self._deadline:
            raise PinnedTestsIncompleteError('deadline reached')
        return result

    def changed_paths(self, base: str, head: str) -> tuple[str, ...]:
        result = self._git('diff', '--name-only', '-z', base, head)
        if getattr(result, 'returncode', 2) != 0:
            raise PinnedTestsIncompleteError('git diff failed')
        raw = result.stdout or b''
        return tuple(
            name for name in raw.decode('utf-8', 'surrogateescape').split('\0') if name
        )

    def list_files(self, rev: str) -> tuple[str, ...]:
        result = self._git('ls-tree', '-r', '-z', '--name-only', rev)
        if getattr(result, 'returncode', 2) != 0:
            raise PinnedTestsIncompleteError('git ls-tree failed')
        raw = result.stdout or b''
        files = tuple(
            name for name in raw.decode('utf-8', 'surrogateescape').split('\0') if name
        )
        self._files_cache[rev] = set(files)
        return files

    def read_file(self, rev: str, path: str) -> str | None:
        known = self._files_cache.get(rev)
        if known is not None and path not in known:
            return None
        result = self._git('show', f'{rev}:{path}')
        if getattr(result, 'returncode', 2) != 0:
            if known is None:
                self.list_files(rev)
                if path not in self._files_cache[rev]:
                    return None
            raise PinnedTestsIncompleteError(f'git show failed for {rev}:{path}')
        raw = result.stdout or b''
        return raw.decode('utf-8', 'surrogateescape')


@dataclass(frozen=True)
class _ClassDefs:
    header: tuple[str, ...]
    methods: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class _ModuleDefs:
    names: dict[str, tuple[str, ...]]
    classes: dict[str, _ClassDefs]


@dataclass(frozen=True)
class _ModuleChanges:
    changed_names: frozenset[str]
    changed_methods: dict[str, frozenset[str]]


def _dump(node: ast.AST) -> str:
    return ast.dump(node, include_attributes=False)


def _target_names(target: ast.AST) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        found: list[str] = []
        for elt in target.elts:
            found.extend(_target_names(elt))
        return found
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    return []


def _iter_block_stmts(stmts):
    """Yield statements in a module or class block, descending into control flow."""
    for stmt in stmts:
        yield stmt
        if isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
            yield from _iter_block_stmts(stmt.body)
            yield from _iter_block_stmts(stmt.orelse)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            yield from _iter_block_stmts(stmt.body)
        elif isinstance(stmt, ast.Try) or (
            hasattr(ast, 'TryStar') and isinstance(stmt, ast.TryStar)
        ):
            yield from _iter_block_stmts(stmt.body)
            for handler in stmt.handlers:
                yield from _iter_block_stmts(handler.body)
            yield from _iter_block_stmts(stmt.orelse)
            yield from _iter_block_stmts(stmt.finalbody)
        elif hasattr(ast, 'Match') and isinstance(stmt, ast.Match):
            for case in stmt.cases:
                yield from _iter_block_stmts(case.body)


def _extract_class_defs(cls_node: ast.ClassDef) -> _ClassDefs:
    header_parts: list[str] = []
    for item in cls_node.bases:
        header_parts.append(_dump(item))
    for item in cls_node.keywords:
        header_parts.append(_dump(item))
    for item in cls_node.decorator_list:
        header_parts.append(_dump(item))
    for item in getattr(cls_node, 'type_params', ()):
        header_parts.append(_dump(item))
    methods: dict[str, list[str]] = {}
    for stmt in _iter_block_stmts(cls_node.body):
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            methods.setdefault(stmt.name, []).append(_dump(stmt))
        elif not isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While,
                                   ast.With, ast.AsyncWith, ast.Try)):
            if not (hasattr(ast, 'TryStar') and isinstance(stmt, ast.TryStar)) and not (
                hasattr(ast, 'Match') and isinstance(stmt, ast.Match)
            ):
                header_parts.append(_dump(stmt))
    return _ClassDefs(
        header=tuple(header_parts),
        methods={name: tuple(dumps) for name, dumps in methods.items()},
    )


def _extract_module_defs(source: str) -> _ModuleDefs:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError) as exc:
        raise PinnedTestsIncompleteError('unparseable production module') from exc
    names: dict[str, list[str]] = {}
    classes: dict[str, _ClassDefs] = {}
    for stmt in _iter_block_stmts(tree.body):
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.setdefault(stmt.name, []).append(_dump(stmt))
        elif isinstance(stmt, ast.ClassDef):
            classes[stmt.name] = _extract_class_defs(stmt)
        elif isinstance(stmt, ast.Assign):
            dumped = _dump(stmt)
            for target in stmt.targets:
                for name in _target_names(target):
                    names.setdefault(name, []).append(dumped)
        elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
            if isinstance(stmt.target, ast.Name):
                names.setdefault(stmt.target.id, []).append(_dump(stmt))
        elif hasattr(ast, 'TypeAlias') and isinstance(stmt, ast.TypeAlias):
            if isinstance(stmt.name, ast.Name):
                names.setdefault(stmt.name.id, []).append(_dump(stmt))
    return _ModuleDefs(
        names={k: tuple(v) for k, v in names.items()},
        classes=classes,
    )


def _diff_module_defs(
    base_defs: _ModuleDefs | None,
    head_defs: _ModuleDefs | None,
) -> _ModuleChanges | None:
    if base_defs is None and head_defs is None:
        return None
    changed_names: set[str] = set()
    changed_methods: dict[str, set[str]] = {}

    if base_defs is None or head_defs is None:
        present = head_defs if head_defs is not None else base_defs
        assert present is not None
        changed_names.update(present.names)
        for cls_name, cls_def in present.classes.items():
            changed_names.add(cls_name)
            if cls_def.methods:
                changed_methods[cls_name] = set(cls_def.methods)
    else:
        for name in set(base_defs.names) | set(head_defs.names):
            if base_defs.names.get(name) != head_defs.names.get(name):
                changed_names.add(name)
        for cls_name in set(base_defs.classes) | set(head_defs.classes):
            b_cls = base_defs.classes.get(cls_name)
            h_cls = head_defs.classes.get(cls_name)
            if b_cls is None or h_cls is None:
                changed_names.add(cls_name)
                present_cls = h_cls if h_cls is not None else b_cls
                assert present_cls is not None
                if present_cls.methods:
                    changed_methods[cls_name] = set(present_cls.methods)
            else:
                if b_cls.header != h_cls.header:
                    changed_names.add(cls_name)
                for m_name in set(b_cls.methods) | set(h_cls.methods):
                    if b_cls.methods.get(m_name) != h_cls.methods.get(m_name):
                        changed_methods.setdefault(cls_name, set()).add(m_name)

    if not changed_names and not changed_methods:
        return None
    return _ModuleChanges(
        changed_names=frozenset(changed_names),
        changed_methods={k: frozenset(v) for k, v in changed_methods.items()},
    )


def _module_import_names(path: str, all_files: set[str]) -> tuple[str, ...]:
    """Return importable dotted module names for a repository .py path."""
    if not path.endswith('.py'):
        return ()
    parts = path[:-3].split('/')
    if parts[-1] == '__init__':
        parts = parts[:-1]
    if not parts:
        return ()

    # Walk up while parent directories are Python packages (__init__.py).
    dir_parts = path.split('/')[:-1]
    pkg_start = len(dir_parts)
    while pkg_start > 0:
        init_path = '/'.join(dir_parts[:pkg_start] + ['__init__.py'])
        if init_path in all_files:
            pkg_start -= 1
        else:
            break
    canonical = '.'.join(parts[pkg_start:])
    names = [canonical]
    # When no __init__.py exists above a file in a subdirectory (e.g. a plain
    # fixture directory), also allow the full dotted path if different.
    full = '.'.join(parts)
    if full not in names:
        names.append(full)
    return tuple(names)


class _MatchFound(Exception):
    pass


class _ReferenceAnalyzer:
    """Scoped AST analyzer binding attributes to imported types and instances."""

    def __init__(self, changed_by_module: dict[str, _ModuleChanges]):
        self._changed = changed_by_module
        self._module_prefixes: set[str] = set()
        for mod in changed_by_module:
            parts = mod.split('.')
            for idx in range(1, len(parts)):
                self._module_prefixes.add('.'.join(parts[:idx]))

    def references_change(self, tree: ast.Module) -> bool:
        module_env: dict[str, tuple] = {}
        wildcard_mods: set[str] = set()
        try:
            self._visit_block(
                tree.body,
                env=module_env,
                module_env=module_env,
                wildcard_mods=wildcard_mods,
                class_self=None,
                class_bases=(),
                local_funcs={},
                local_classes={},
            )
        except _MatchFound:
            return True
        return False

    def _resolve_name(self, name: str, env: dict, module_env: dict, wildcard_mods: set[str]):
        if name in env:
            return env[name]
        if name in module_env:
            return module_env[name]
        for mod in wildcard_mods:
            changes = self._changed[mod]
            if name in changes.changed_names:
                raise _MatchFound()
            if name in changes.changed_methods:
                return ('type', mod, name)
        return None

    def _check_patch_string(self, target: str):
        for mod, changes in self._changed.items():
            prefix = mod + '.'
            if not target.startswith(prefix):
                continue
            rest = target[len(prefix):]
            if rest in changes.changed_names:
                raise _MatchFound()
            if '.' in rest:
                cls_name, _, attr = rest.partition('.')
                if attr in changes.changed_methods.get(cls_name, ()):
                    raise _MatchFound()

    def _eval_expr(self, node: ast.AST | None, env: dict, module_env: dict,
                   wildcard_mods: set[str], class_self: dict | None,
                   class_bases: tuple, local_funcs: dict, local_classes: dict):
        if node is None:
            return None
        if isinstance(node, ast.Name):
            return self._resolve_name(node.id, env, module_env, wildcard_mods)
        if isinstance(node, ast.Attribute):
            base_val = self._eval_expr(
                node.value, env, module_env, wildcard_mods,
                class_self, class_bases, local_funcs, local_classes)
            attr = node.attr
            if base_val is None:
                return None
            kind = base_val[0]
            if kind == 'self' and class_self is not None:
                return class_self.get(attr)
            if kind == 'pkg_prefix':
                full = f'{base_val[1]}.{attr}'
                if full in self._changed:
                    return ('module', full)
                if full in self._module_prefixes:
                    return ('pkg_prefix', full)
                return None
            if kind == 'module':
                mod = base_val[1]
                changes = self._changed[mod]
                if attr in changes.changed_names:
                    raise _MatchFound()
                if attr in changes.changed_methods:
                    return ('type', mod, attr)
                submod = f'{mod}.{attr}'
                if submod in self._changed:
                    return ('module', submod)
                if submod in self._module_prefixes:
                    return ('pkg_prefix', submod)
                return None
            if kind in ('type', 'instance'):
                mod, cls_name = base_val[1], base_val[2]
                if attr in self._changed[mod].changed_methods.get(cls_name, ()):
                    raise _MatchFound()
                return None
            if kind in ('local_class', 'local_instance'):
                bases = base_val[2]
                for mod, cls_name in bases:
                    if attr in self._changed[mod].changed_methods.get(cls_name, ()):
                        raise _MatchFound()
                return None
            return None
        if isinstance(node, ast.Call):
            if (isinstance(node.func, ast.Name) and node.func.id == 'super' and
                    not node.args and class_bases):
                return ('local_instance', '<super>', class_bases)
            func_val = self._eval_expr(
                node.func, env, module_env, wildcard_mods,
                class_self, class_bases, local_funcs, local_classes)
            arg_vals = [
                self._eval_expr(
                    arg, env, module_env, wildcard_mods,
                    class_self, class_bases, local_funcs, local_classes)
                for arg in node.args
            ]
            kw_vals = {}
            for kw in node.keywords:
                val = self._eval_expr(
                    kw.value, env, module_env, wildcard_mods,
                    class_self, class_bases, local_funcs, local_classes)
                if kw.arg:
                    kw_vals[kw.arg] = (kw.value, val)
            # patch.object(target, 'method_name')
            is_patch_object = (
                (isinstance(node.func, ast.Attribute) and node.func.attr == 'object') or
                (isinstance(node.func, ast.Name) and node.func.id == 'patch_object')
            )
            if is_patch_object and arg_vals:
                target_val = arg_vals[0]
                attr_node = node.args[1] if len(node.args) >= 2 else (
                    kw_vals['attribute'][0] if 'attribute' in kw_vals else None)
                if isinstance(attr_node, ast.Constant) and isinstance(attr_node.value, str):
                    self._check_target_attr(target_val, attr_node.value)
            # patch('mod.Name') / patch('mod.Cls.method')
            is_patch = (
                (isinstance(node.func, ast.Name) and node.func.id == 'patch') or
                (isinstance(node.func, ast.Attribute) and node.func.attr == 'patch')
            )
            if is_patch and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    self._check_patch_string(first.value)
            if func_val is None:
                return None
            if func_val[0] == 'type':
                return ('instance', func_val[1], func_val[2])
            if func_val[0] == 'local_class':
                return ('local_instance', func_val[1], func_val[2])
            if func_val[0] == 'local_func':
                return func_val[1]
            return None

        # Walk child expressions for any nested references.
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                self._eval_expr(
                    child, env, module_env, wildcard_mods,
                    class_self, class_bases, local_funcs, local_classes)
        return None

    def _check_target_attr(self, target_val, attr: str):
        if target_val is None:
            return
        if target_val[0] in ('type', 'instance'):
            mod, cls_name = target_val[1], target_val[2]
            if attr in self._changed[mod].changed_methods.get(cls_name, ()):
                raise _MatchFound()
        elif target_val[0] in ('local_class', 'local_instance'):
            for mod, cls_name in target_val[2]:
                if attr in self._changed[mod].changed_methods.get(cls_name, ()):
                    raise _MatchFound()

    def _bind_target(self, target: ast.AST, value, env: dict, class_self: dict | None):
        if isinstance(target, ast.Name):
            if value is None:
                env.pop(target.id, None)
            else:
                env[target.id] = value
        elif (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and
              target.value.id == 'self' and class_self is not None):
            if value is None:
                class_self.pop(target.attr, None)
            else:
                class_self[target.attr] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._bind_target(elt, None, env, class_self)

    def _visit_block(self, stmts, *, env: dict, module_env: dict, wildcard_mods: set[str],
                     class_self: dict | None, class_bases: tuple,
                     local_funcs: dict, local_classes: dict,
                     return_values: list | None = None):
        for stmt in stmts:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    top = alias.name.split('.')[0]
                    bound_name = alias.asname or top
                    if alias.asname:
                        if alias.name in self._changed:
                            env[bound_name] = ('module', alias.name)
                        elif alias.name in self._module_prefixes:
                            env[bound_name] = ('pkg_prefix', alias.name)
                    else:
                        if top in self._changed:
                            env[bound_name] = ('module', top)
                        elif top in self._module_prefixes:
                            env[bound_name] = ('pkg_prefix', top)
            elif isinstance(stmt, ast.ImportFrom):
                if stmt.level or not stmt.module:
                    continue
                mod = stmt.module
                for alias in stmt.names:
                    if alias.name == '*':
                        if mod in self._changed:
                            wildcard_mods.add(mod)
                        continue
                    bound = alias.asname or alias.name
                    if mod in self._changed:
                        changes = self._changed[mod]
                        if alias.name in changes.changed_names:
                            raise _MatchFound()
                        if alias.name in changes.changed_methods:
                            env[bound] = ('type', mod, alias.name)
                    submod = f'{mod}.{alias.name}'
                    if submod in self._changed:
                        env[bound] = ('module', submod)
                    elif submod in self._module_prefixes:
                        env[bound] = ('pkg_prefix', submod)
            elif isinstance(stmt, ast.Assign):
                val = self._eval_expr(
                    stmt.value, env, module_env, wildcard_mods,
                    class_self, class_bases, local_funcs, local_classes)
                for target in stmt.targets:
                    self._bind_target(target, val, env, class_self)
            elif isinstance(stmt, ast.AnnAssign):
                val = self._eval_expr(
                    stmt.value, env, module_env, wildcard_mods,
                    class_self, class_bases, local_funcs, local_classes)
                if val is None:
                    ann_val = self._eval_expr(
                        stmt.annotation, env, module_env, wildcard_mods,
                        class_self, class_bases, local_funcs, local_classes)
                    if ann_val is not None and ann_val[0] == 'type':
                        val = ('instance', ann_val[1], ann_val[2])
                self._bind_target(stmt.target, val, env, class_self)
            elif isinstance(stmt, ast.AugAssign):
                self._eval_expr(
                    stmt.target, env, module_env, wildcard_mods,
                    class_self, class_bases, local_funcs, local_classes)
                self._eval_expr(
                    stmt.value, env, module_env, wildcard_mods,
                    class_self, class_bases, local_funcs, local_classes)
            elif isinstance(stmt, ast.Return):
                val = self._eval_expr(
                    stmt.value, env, module_env, wildcard_mods,
                    class_self, class_bases, local_funcs, local_classes)
                if return_values is not None and val is not None:
                    return_values.append(val)
            elif isinstance(stmt, ast.Expr):
                self._eval_expr(
                    stmt.value, env, module_env, wildcard_mods,
                    class_self, class_bases, local_funcs, local_classes)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in stmt.decorator_list:
                    self._eval_expr(
                        dec, env, module_env, wildcard_mods,
                        class_self, class_bases, local_funcs, local_classes)
                func_env = dict(env)
                all_args = list(stmt.args.posonlyargs) + list(stmt.args.args) + list(stmt.args.kwonlyargs)
                if stmt.args.vararg:
                    all_args.append(stmt.args.vararg)
                if stmt.args.kwarg:
                    all_args.append(stmt.args.kwarg)
                for arg in all_args:
                    if arg.annotation:
                        ann = self._eval_expr(
                            arg.annotation, env, module_env, wildcard_mods,
                            class_self, class_bases, local_funcs, local_classes)
                        if ann is not None and ann[0] == 'type':
                            func_env[arg.arg] = ('instance', ann[1], ann[2])
                        elif ann is not None and ann[0] == 'local_class':
                            func_env[arg.arg] = ('local_instance', ann[1], ann[2])
                if class_self is not None and all_args:
                    func_env.setdefault(all_args[0].arg, ('self',))
                for default in list(stmt.args.defaults) + list(stmt.args.kw_defaults):
                    if default is not None:
                        self._eval_expr(
                            default, env, module_env, wildcard_mods,
                            class_self, class_bases, local_funcs, local_classes)
                rets: list = []
                self._visit_block(
                    stmt.body,
                    env=func_env,
                    module_env=module_env,
                    wildcard_mods=wildcard_mods,
                    class_self=class_self,
                    class_bases=class_bases,
                    local_funcs=local_funcs,
                    local_classes=local_classes,
                    return_values=rets,
                )
                ret_val = rets[0] if len({r for r in rets}) == 1 else None
                bound_fn = ('local_func', ret_val)
                env[stmt.name] = bound_fn
                local_funcs[stmt.name] = bound_fn
            elif isinstance(stmt, ast.ClassDef):
                for dec in stmt.decorator_list:
                    self._eval_expr(
                        dec, env, module_env, wildcard_mods,
                        class_self, class_bases, local_funcs, local_classes)
                bases: list[tuple[str, str]] = []
                for base in stmt.bases:
                    bval = self._eval_expr(
                        base, env, module_env, wildcard_mods,
                        class_self, class_bases, local_funcs, local_classes)
                    if bval is not None:
                        if bval[0] == 'type':
                            bases.append((bval[1], bval[2]))
                        elif bval[0] == 'local_class':
                            bases.extend(bval[2])
                cls_tuple = ('local_class', stmt.name, tuple(bases))
                env[stmt.name] = cls_tuple
                local_classes[stmt.name] = cls_tuple
                cls_env = dict(env)
                cls_self: dict = {}
                setup_stmts = [
                    s for s in stmt.body
                    if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and
                    s.name in ('setUp', 'setUpClass', 'asyncSetUp')
                ]
                other_stmts = [s for s in stmt.body if s not in setup_stmts]
                self._visit_block(
                    setup_stmts + other_stmts,
                    env=cls_env,
                    module_env=module_env,
                    wildcard_mods=wildcard_mods,
                    class_self=cls_self,
                    class_bases=tuple(bases),
                    local_funcs=dict(local_funcs),
                    local_classes=dict(local_classes),
                )
            elif isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
                if isinstance(stmt, ast.If):
                    self._eval_expr(
                        stmt.test, env, module_env, wildcard_mods,
                        class_self, class_bases, local_funcs, local_classes)
                elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                    self._eval_expr(
                        stmt.iter, env, module_env, wildcard_mods,
                        class_self, class_bases, local_funcs, local_classes)
                else:
                    self._eval_expr(
                        stmt.test, env, module_env, wildcard_mods,
                        class_self, class_bases, local_funcs, local_classes)
                self._visit_block(
                    stmt.body, env=env, module_env=module_env, wildcard_mods=wildcard_mods,
                    class_self=class_self, class_bases=class_bases,
                    local_funcs=local_funcs, local_classes=local_classes,
                    return_values=return_values)
                self._visit_block(
                    stmt.orelse, env=env, module_env=module_env, wildcard_mods=wildcard_mods,
                    class_self=class_self, class_bases=class_bases,
                    local_funcs=local_funcs, local_classes=local_classes,
                    return_values=return_values)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    ctx_val = self._eval_expr(
                        item.context_expr, env, module_env, wildcard_mods,
                        class_self, class_bases, local_funcs, local_classes)
                    if item.optional_vars is not None:
                        self._bind_target(item.optional_vars, ctx_val, env, class_self)
                self._visit_block(
                    stmt.body, env=env, module_env=module_env, wildcard_mods=wildcard_mods,
                    class_self=class_self, class_bases=class_bases,
                    local_funcs=local_funcs, local_classes=local_classes,
                    return_values=return_values)
            elif isinstance(stmt, ast.Try) or (
                hasattr(ast, 'TryStar') and isinstance(stmt, ast.TryStar)
            ):
                self._visit_block(
                    stmt.body, env=env, module_env=module_env, wildcard_mods=wildcard_mods,
                    class_self=class_self, class_bases=class_bases,
                    local_funcs=local_funcs, local_classes=local_classes,
                    return_values=return_values)
                for handler in stmt.handlers:
                    if handler.type is not None:
                        self._eval_expr(
                            handler.type, env, module_env, wildcard_mods,
                            class_self, class_bases, local_funcs, local_classes)
                    self._visit_block(
                        handler.body, env=env, module_env=module_env, wildcard_mods=wildcard_mods,
                        class_self=class_self, class_bases=class_bases,
                        local_funcs=local_funcs, local_classes=local_classes,
                        return_values=return_values)
                self._visit_block(
                    stmt.orelse, env=env, module_env=module_env, wildcard_mods=wildcard_mods,
                    class_self=class_self, class_bases=class_bases,
                    local_funcs=local_funcs, local_classes=local_classes,
                    return_values=return_values)
                self._visit_block(
                    stmt.finalbody, env=env, module_env=module_env, wildcard_mods=wildcard_mods,
                    class_self=class_self, class_bases=class_bases,
                    local_funcs=local_funcs, local_classes=local_classes,
                    return_values=return_values)
            elif hasattr(ast, 'Match') and isinstance(stmt, ast.Match):
                self._eval_expr(
                    stmt.subject, env, module_env, wildcard_mods,
                    class_self, class_bases, local_funcs, local_classes)
                for case in stmt.cases:
                    self._visit_block(
                        case.body, env=env, module_env=module_env, wildcard_mods=wildcard_mods,
                        class_self=class_self, class_bases=class_bases,
                        local_funcs=local_funcs, local_classes=local_classes,
                        return_values=return_values)
            else:
                for child in ast.iter_child_nodes(stmt):
                    if isinstance(child, ast.expr):
                        self._eval_expr(
                            child, env, module_env, wildcard_mods,
                            class_self, class_bases, local_funcs, local_classes)


def _admitted_test_stem(profile: test_profile.TestProfile, path: str) -> str | None:
    if profile.kind_for(path) != 'unittest':
        return None
    name = path.rsplit('/', 1)[-1]
    if not name.endswith('.py') or _MODULE.fullmatch(name[:-3]) is None:
        return None
    return name[:-3]


def _check_deadline(deadline: float | None, monotonic) -> None:
    if deadline is not None and monotonic() >= deadline:
        raise PinnedTestsIncompleteError('deadline reached')


def find_pinned_tests(
    reader,
    base: str,
    head: str,
    *,
    profile=None,
    changed_paths=None,
    deadline: float | None = None,
    monotonic=time.monotonic,
) -> PinnedTestsResult:
    """Return test modules at ``head`` that reference definitions changed since ``base``."""
    if profile is None:
        try:
            profile = test_profile.default_profile()
        except Exception:
            return PinnedTestsResult(modules=(), complete=False, code=PINNED_TESTS_INCOMPLETE)
    if type(profile) is not test_profile.TestProfile or not profile.entries:
        return PinnedTestsResult(modules=(), complete=False, code=PINNED_TESTS_INCOMPLETE)

    if deadline is None:
        deadline = monotonic() + read_scope_advice.PRECISE_SEARCH_MAX_SECONDS

    pinned: set[str] = set()
    incomplete = False

    try:
        _check_deadline(deadline, monotonic)
        head_files = tuple(reader.list_files(head))
        head_file_set = set(head_files)
        base_files = tuple(reader.list_files(base))
        all_files = head_file_set | set(base_files)

        if changed_paths is None:
            if hasattr(reader, 'changed_paths'):
                changed_paths = tuple(reader.changed_paths(base, head))
            else:
                changed_paths = tuple(sorted(all_files))

        changed_by_module: dict[str, _ModuleChanges] = {}
        for path in sorted(set(changed_paths)):
            _check_deadline(deadline, monotonic)
            if type(path) is not str or not path.endswith('.py'):
                continue
            if profile.kind_for(path) is not None:
                continue
            base_src = reader.read_file(base, path)
            head_src = reader.read_file(head, path)
            if base_src == head_src:
                continue
            try:
                base_defs = _extract_module_defs(base_src) if base_src is not None else None
                head_defs = _extract_module_defs(head_src) if head_src is not None else None
            except PinnedTestsIncompleteError:
                incomplete = True
                continue
            changes = _diff_module_defs(base_defs, head_defs)
            if changes is None:
                continue
            for mod_name in _module_import_names(path, all_files):
                changed_by_module[mod_name] = changes

        if not changed_by_module:
            return PinnedTestsResult(
                modules=(),
                complete=not incomplete,
                code=PINNED_TESTS_INCOMPLETE if incomplete else None,
            )

        analyzer = _ReferenceAnalyzer(changed_by_module)
        for path in sorted(head_files):
            _check_deadline(deadline, monotonic)
            stem = _admitted_test_stem(profile, path)
            if stem is None:
                continue
            test_src = reader.read_file(head, path)
            if test_src is None:
                incomplete = True
                continue
            try:
                test_tree = ast.parse(test_src)
            except (SyntaxError, ValueError):
                # F2: an unparseable result-head test marks the result incomplete.
                incomplete = True
                continue
            if analyzer.references_change(test_tree):
                pinned.add(stem)
    except (PinnedTestsIncompleteError, OSError, TimeoutError):
        incomplete = True

    return PinnedTestsResult(
        modules=tuple(sorted(pinned)),
        complete=not incomplete,
        code=PINNED_TESTS_INCOMPLETE if incomplete else None,
    )
