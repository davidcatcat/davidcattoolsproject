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
    return []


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


def _extract_definitions(tree: ast.Module) -> dict[str, tuple[str, ...]]:
    """Map defined names in a module to canonical AST representation tuples."""
    collected: dict[str, list[str]] = {}

    def add(name: str, dump: str) -> None:
        collected.setdefault(name, []).append(dump)

    def walk_class(cls_node: ast.ClassDef) -> None:
        add(cls_node.name, _class_own_dump(cls_node))
        for item in cls_node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add(item.name, ast.dump(item))
            elif isinstance(item, ast.ClassDef):
                walk_class(item)

    def walk_stmts(stmts) -> None:
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add(stmt.name, ast.dump(stmt))
            elif isinstance(stmt, ast.ClassDef):
                walk_class(stmt)
            elif isinstance(stmt, ast.Assign):
                dump = ast.dump(stmt)
                for target in stmt.targets:
                    for name in _target_names(target):
                        add(name, dump)
            elif isinstance(stmt, ast.AnnAssign):
                if isinstance(stmt.target, ast.Name):
                    add(stmt.target.id, ast.dump(stmt))
            elif isinstance(stmt, ast.AugAssign):
                if isinstance(stmt.target, ast.Name):
                    add(stmt.target.id, ast.dump(stmt))
            elif isinstance(stmt, ast.If):
                walk_stmts(stmt.body)
                walk_stmts(stmt.orelse)
            elif isinstance(stmt, _TRY_TYPES):
                walk_stmts(stmt.body)
                for handler in stmt.handlers:
                    walk_stmts(handler.body)
                walk_stmts(stmt.orelse)
                walk_stmts(stmt.finalbody)

    walk_stmts(tree.body)
    return {name: tuple(dumps) for name, dumps in collected.items()}


def _changed_names_for_source(base_src: Optional[str], head_src: Optional[str], path: str) -> set[str]:
    """Return names whose definitions differ between base_src and head_src.

    Raises SyntaxError or ValueError if a non-None source cannot be parsed.
    """
    base_defs: dict[str, tuple[str, ...]] = {}
    head_defs: dict[str, tuple[str, ...]] = {}
    if base_src is not None:
        base_defs = _extract_definitions(ast.parse(base_src, filename=path))
    if head_src is not None:
        head_defs = _extract_definitions(ast.parse(head_src, filename=path))
    changed = set()
    for name in set(base_defs) | set(head_defs):
        if base_defs.get(name) != head_defs.get(name):
            changed.add(name)
    return changed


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

    changed_names: set[str] = set()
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
            changed_names.update(_changed_names_for_source(base_src, head_src, path))
        except (SyntaxError, ValueError):
            return _incomplete()

    if not changed_names:
        return PinnedTestsResult(modules=(), paths=(), complete=True, code=None)

    if timed_out():
        return _incomplete()

    try:
        head_files = sorted(set(reader.list_files(head)))
    except Exception:
        return _incomplete()

    test_entries = []
    for path in head_files:
        stem = _module_stem(valid_profile, path)
        if stem is not None:
            test_entries.append((stem, path))

    if not test_entries:
        return PinnedTestsResult(modules=(), paths=(), complete=True, code=None)

    alternatives = '|'.join(re.escape(name) for name in sorted(changed_names))
    pattern = re.compile(r'(?<![A-Za-z0-9_])(?:' + alternatives + r')(?![A-Za-z0-9_])')

    matched_stems: set[str] = set()
    matched_paths: set[str] = set()
    for stem, path in test_entries:
        if timed_out():
            return _incomplete()
        try:
            test_src = reader.read_file(head, path)
        except Exception:
            return _incomplete()
        if test_src is not None and pattern.search(test_src) is not None:
            matched_stems.add(stem)
            matched_paths.add(path)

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
