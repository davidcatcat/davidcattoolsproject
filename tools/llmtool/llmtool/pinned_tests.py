"""#3662: deterministic pinned-test discovery from base and result head.

Given two revisions (``base`` and ``head``) and an injected repository content
reader, finds every ``unittest`` test module present at ``head`` (classified by
``TestProfile``) that references a function, method, type definition, or
module-level value whose definition changed, was added, or was removed between
``base`` and ``head``.

The search runs under ``read_scope_advice.PRECISE_SEARCH_MAX_SECONDS`` and is
never bounded by a count.  An unparseable changed production module, a reader
failure, or reaching the deadline yields an explicit incomplete mark with the
fixed code ``PINNED_TESTS_INCOMPLETE``; no partial list is presented as
complete.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import time
from typing import Callable, Iterable, Mapping, Optional

from . import read_scope_advice
from . import test_profile

PINNED_TESTS_INCOMPLETE = 'PINNED_TESTS_INCOMPLETE'
DEFAULT_SEARCH_DEADLINE_SECONDS = read_scope_advice.PRECISE_SEARCH_MAX_SECONDS

_MODULE_STEM = re.compile(r'test_[a-z0-9_]{1,80}\Z')
_DOTTED_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*\Z')
_IDENT = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
_GIT_CALL_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class PinnedTestsResult:
    """Result of pinned-test discovery between two revisions."""

    modules: tuple[str, ...]
    paths: tuple[str, ...]
    complete: bool
    incomplete_code: Optional[str] = None
    changed_names: tuple[str, ...] = ()


class DictRepoReader:
    """In-memory two-revision repository reader for tests and pure callers."""

    def __init__(self, revisions: Mapping[str, Mapping[str, str]]):
        self._revisions = revisions

    def changed_paths(self, base: str, head: str) -> tuple[str, ...]:
        base_files = self._revisions.get(base)
        head_files = self._revisions.get(head)
        if base_files is None or head_files is None:
            raise KeyError('revision not found')
        paths = set(base_files) | set(head_files)
        return tuple(sorted(p for p in paths if base_files.get(p) != head_files.get(p)))

    def list_paths(self, rev: str) -> tuple[str, ...]:
        files = self._revisions.get(rev)
        if files is None:
            raise KeyError(rev)
        return tuple(sorted(files))

    def read_text(self, rev: str, path: str) -> Optional[str]:
        files = self._revisions.get(rev)
        if files is None:
            raise KeyError(rev)
        return files.get(path)


class GitRepoReader:
    """Read-only git repository content reader at two revisions."""

    def __init__(self, root: str | Path, *, runner=None):
        self._root = str(root)
        self._run = runner or subprocess.run

    def _git(self, *args: str, allow_missing: bool = False) -> Optional[bytes]:
        result = self._run(
            ['git', '-C', self._root, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=_GIT_CALL_TIMEOUT_SECONDS,
            check=False,
        )
        if result.returncode == 0:
            return result.stdout
        if allow_missing and result.returncode in (1, 128):
            return None
        raise OSError(f'git {args[0]} failed with code {result.returncode}')

    def changed_paths(self, base: str, head: str) -> tuple[str, ...]:
        raw = self._git('diff', '--name-only', '--no-renames', '-z', base, head, '--')
        return tuple(
            sorted(
                name
                for name in raw.decode('utf-8', 'surrogateescape').split('\0')
                if name
            )
        )

    def list_paths(self, rev: str) -> tuple[str, ...]:
        raw = self._git('ls-tree', '-r', '-z', '--name-only', rev)
        return tuple(
            sorted(
                name
                for name in raw.decode('utf-8', 'surrogateescape').split('\0')
                if name
            )
        )

    def read_text(self, rev: str, path: str) -> Optional[str]:
        exists = self._git('cat-file', '-e', f'{rev}:{path}', allow_missing=True)
        if exists is None:
            return None
        raw = self._git('cat-file', '-p', f'{rev}:{path}')
        return raw.decode('utf-8', 'replace')


def _validate_profile(profile) -> test_profile.TestProfile:
    if profile is None:
        profile = test_profile.default_profile()
    if type(profile) is not test_profile.TestProfile or not profile.entries:
        raise test_profile.TestProfileError()
    for pattern, kind in profile.entries:
        if (type(pattern) is not re.Pattern or
                not isinstance(pattern.pattern, str) or
                not isinstance(kind, str) or kind not in ('unittest', 'script')):
            raise test_profile.TestProfileError()
    return profile


def _unittest_stem(profile: test_profile.TestProfile, path: str) -> Optional[str]:
    if profile.kind_for(path) != 'unittest':
        return None
    name = path.rsplit('/', 1)[-1]
    if not name.endswith('.py') or _MODULE_STEM.fullmatch(name[:-3]) is None:
        return None
    return name[:-3]


def _target_names(target: ast.AST) -> Iterable[str]:
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            yield from _target_names(elt)
    elif isinstance(target, ast.Starred):
        yield from _target_names(target.value)


def _dump(node: ast.AST) -> str:
    return ast.dump(node, include_attributes=False)


def _record_def(defs: dict[str, tuple[str, ...]], name: str, signature: str) -> None:
    defs[name] = defs.get(name, ()) + (signature,)


def _class_signature(node: ast.ClassDef) -> str:
    """Canonical representation of a ClassDef excluding nested method/class bodies."""
    non_member_stmts = [
        _dump(stmt)
        for stmt in node.body
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    type_params = [_dump(tp) for tp in getattr(node, 'type_params', ())]
    parts = [
        node.name,
        [_dump(base) for base in node.bases],
        [_dump(kw) for kw in node.keywords],
        [_dump(dec) for dec in node.decorator_list],
        type_params,
        non_member_stmts,
    ]
    return repr(parts)


def _collect_class(defs: dict[str, tuple[str, ...]], cls_node: ast.ClassDef) -> None:
    _record_def(defs, cls_node.name, _class_signature(cls_node))
    for stmt in cls_node.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _record_def(defs, stmt.name, _dump(stmt))
        elif isinstance(stmt, ast.ClassDef):
            _collect_class(defs, stmt)


def _collect_module_stmts(defs: dict[str, tuple[str, ...]], stmts: Iterable[ast.AST]) -> None:
    type_alias_cls = getattr(ast, 'TypeAlias', None)
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _record_def(defs, stmt.name, _dump(stmt))
        elif isinstance(stmt, ast.ClassDef):
            _collect_class(defs, stmt)
        elif isinstance(stmt, ast.Assign):
            dumped = _dump(stmt)
            for target in stmt.targets:
                for name in _target_names(target):
                    _record_def(defs, name, dumped)
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name):
                _record_def(defs, stmt.target.id, _dump(stmt))
        elif isinstance(stmt, ast.AugAssign):
            if isinstance(stmt.target, ast.Name):
                _record_def(defs, stmt.target.id, _dump(stmt))
        elif type_alias_cls is not None and isinstance(stmt, type_alias_cls):
            if isinstance(stmt.name, ast.Name):
                _record_def(defs, stmt.name.id, _dump(stmt))
        elif isinstance(stmt, ast.If):
            _collect_module_stmts(defs, stmt.body)
            _collect_module_stmts(defs, stmt.orelse)
        elif isinstance(stmt, ast.Try):
            _collect_module_stmts(defs, stmt.body)
            for handler in stmt.handlers:
                _collect_module_stmts(defs, handler.body)
            _collect_module_stmts(defs, stmt.orelse)
            _collect_module_stmts(defs, stmt.finalbody)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            _collect_module_stmts(defs, stmt.body)


def _extract_definitions(source: Optional[str]) -> dict[str, tuple[str, ...]]:
    """Extract canonical AST signatures of functions, methods, classes, and module values."""
    if source is None:
        return {}
    tree = ast.parse(source)
    defs: dict[str, tuple[str, ...]] = {}
    _collect_module_stmts(defs, tree.body)
    return defs


def _referenced_names(source: str) -> set[str]:
    """Return identifier names referenced by a Python test module."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, TypeError):
        return set(_IDENT.findall(source))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.alias):
            for part in node.name.split('.'):
                if part and part != '*':
                    names.add(part)
        elif isinstance(node, ast.Call):
            for arg in list(node.args) + [kw.value for kw in node.keywords]:
                if (isinstance(arg, ast.Constant) and isinstance(arg.value, str) and
                        _DOTTED_NAME.fullmatch(arg.value) is not None):
                    for part in arg.value.split('.'):
                        names.add(part)
    return names


def pinned_test_modules(
    base: str,
    head: str,
    *,
    reader,
    profile: Optional[test_profile.TestProfile] = None,
    timeout_seconds: Optional[float] = None,
    clock: Callable[[], float] = time.monotonic,
) -> PinnedTestsResult:
    """Return test modules at ``head`` that reference definitions changed since ``base``.

    Pure apart from ``reader`` and ``clock``.  Never bounded by a count.
    Returns ``complete=False`` with ``incomplete_code=PINNED_TESTS_INCOMPLETE``
    if a changed production module cannot be parsed, if ``reader`` fails, or
    if ``clock()`` reaches the search deadline.
    """
    validated_profile = _validate_profile(profile)
    limit = DEFAULT_SEARCH_DEADLINE_SECONDS if timeout_seconds is None else float(timeout_seconds)
    deadline = clock() + limit

    def incomplete() -> PinnedTestsResult:
        return PinnedTestsResult(
            modules=(),
            paths=(),
            complete=False,
            incomplete_code=PINNED_TESTS_INCOMPLETE,
            changed_names=(),
        )

    if clock() >= deadline:
        return incomplete()

    try:
        changed = tuple(reader.changed_paths(base, head))
    except Exception:
        return incomplete()

    changed_names: set[str] = set()
    for path in changed:
        if clock() >= deadline:
            return incomplete()
        if not path.endswith('.py') or validated_profile.kind_for(path) is not None:
            continue
        try:
            base_text = reader.read_text(base, path)
            head_text = reader.read_text(head, path)
        except Exception:
            return incomplete()
        if base_text == head_text:
            continue
        try:
            base_defs = _extract_definitions(base_text)
            head_defs = _extract_definitions(head_text)
        except (SyntaxError, ValueError, TypeError):
            return incomplete()
        for name in set(base_defs) | set(head_defs):
            if base_defs.get(name) != head_defs.get(name):
                changed_names.add(name)

    if not changed_names:
        return PinnedTestsResult(
            modules=(),
            paths=(),
            complete=True,
            incomplete_code=None,
            changed_names=(),
        )

    if clock() >= deadline:
        return incomplete()

    try:
        head_paths = tuple(reader.list_paths(head))
    except Exception:
        return incomplete()

    matched_paths: list[str] = []
    matched_stems: set[str] = set()
    for path in head_paths:
        if clock() >= deadline:
            return incomplete()
        stem = _unittest_stem(validated_profile, path)
        if stem is None:
            continue
        try:
            source = reader.read_text(head, path)
        except Exception:
            return incomplete()
        if source is None:
            continue
        if _referenced_names(source) & changed_names:
            matched_paths.append(path)
            matched_stems.add(stem)

    return PinnedTestsResult(
        modules=tuple(sorted(matched_stems)),
        paths=tuple(sorted(matched_paths)),
        complete=True,
        incomplete_code=None,
        changed_names=tuple(sorted(changed_names)),
    )
