"""#3662 item 6: deterministic pinned-test discovery from two revisions.

From a base revision and a result head, find every test module present at the
result head (and classified as ``unittest`` by the active TestProfile) that
references a function, method, type definition or module-level value whose
definition changed, was added or was removed between the two revisions.

The result is complete or explicitly marked incomplete with
``PINNED_TESTS_INCOMPLETE``; a partial list is never returned as complete.
"""

from __future__ import annotations

import ast
import copy
import re
import subprocess
import time
from pathlib import Path

from . import test_profile
from .read_scope_advice import PRECISE_SEARCH_MAX_SECONDS

PINNED_TESTS_INCOMPLETE = 'PINNED_TESTS_INCOMPLETE'

_MODULE = re.compile(r'test_[a-z0-9_]{1,80}\Z')
_RUNNER_KINDS = ('unittest', 'script')
_DOTTED_NAME = re.compile(
    r'[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*\Z')
_CALL_TIMEOUT_SECONDS = 20.0
_CTOR_METHODS = frozenset(('__init__', '__new__', '__call__'))


def _validated_profile(profile):
    """Return a validated TestProfile, or None when unusable."""
    if profile is None:
        try:
            profile = test_profile.default_profile()
        except Exception:
            return None
    if type(profile) is not test_profile.TestProfile:
        return None
    try:
        entries = tuple(profile.entries)
    except Exception:
        return None
    if not entries:
        return None
    for entry in entries:
        if not isinstance(entry, (tuple, list)) or len(entry) != 2:
            return None
        pattern, kind = entry
        if not isinstance(pattern, re.Pattern) or not isinstance(pattern.pattern, str):
            return None
        if not isinstance(kind, str) or kind not in _RUNNER_KINDS:
            return None
    return profile


def _unittest_stem(profile, path):
    """Module stem when profile classifies path as unittest, else None."""
    if type(path) is not str or not path.endswith('.py'):
        return None
    if profile.kind_for(path) != 'unittest':
        return None
    stem = path.rsplit('/', 1)[-1][:-3]
    return stem if _MODULE.fullmatch(stem) is not None else None


def _is_production_python(profile, path):
    """True when path is a non-test Python module under profile."""
    return (type(path) is str and path.endswith('.py') and
            profile.kind_for(path) is None)


def _valid_rev(rev):
    return (type(rev) is str and bool(rev) and
            '\0' not in rev and not rev.startswith('-') and
            not any(ch.isspace() for ch in rev))


def _target_names(target):
    """Assigned identifier names from an assignment target AST node."""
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


def _class_signature_dump(node):
    """Canonical AST dump of a ClassDef excluding non-constructor method bodies.

    Changing a regular method's body updates that method's own definition
    without falsely marking every unrelated caller of the class as changed.
    Changing bases, keywords, decorators, class attributes, method names or
    constructor/call methods changes the class dump itself.
    """
    cloned = copy.copy(node)
    body = []
    for stmt in node.body:
        if (isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and
                stmt.name not in _CTOR_METHODS):
            stub = copy.copy(stmt)
            stub.body = [ast.Pass()]
            body.append(stub)
        else:
            body.append(stmt)
    cloned.body = body
    return ast.dump(cloned, include_attributes=False)


def _extract_definitions(tree):
    """Map defined name -> tuple of normalized AST dumps in one module."""
    defs = {}

    def add(name, dump):
        defs.setdefault(name, []).append(dump)

    def walk_class(cls_node):
        add(cls_node.name, _class_signature_dump(cls_node))
        for stmt in cls_node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add(stmt.name, ast.dump(stmt, include_attributes=False))
            elif isinstance(stmt, ast.ClassDef):
                walk_class(stmt)

    def walk_block(stmts):
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add(stmt.name, ast.dump(stmt, include_attributes=False))
            elif isinstance(stmt, ast.ClassDef):
                walk_class(stmt)
            elif hasattr(ast, 'TypeAlias') and isinstance(stmt, ast.TypeAlias):
                if isinstance(stmt.name, ast.Name):
                    add(stmt.name.id, ast.dump(stmt, include_attributes=False))
            elif isinstance(stmt, ast.Assign):
                dump = ast.dump(stmt, include_attributes=False)
                for target in stmt.targets:
                    for name in _target_names(target):
                        add(name, dump)
            elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
                dump = ast.dump(stmt, include_attributes=False)
                for name in _target_names(stmt.target):
                    add(name, dump)
            elif isinstance(stmt, ast.If):
                walk_block(stmt.body)
                walk_block(stmt.orelse)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                walk_block(stmt.body)
            elif isinstance(stmt, ast.Try) or (
                    hasattr(ast, 'TryStar') and isinstance(stmt, ast.TryStar)):
                walk_block(stmt.body)
                for handler in stmt.handlers:
                    walk_block(handler.body)
                walk_block(stmt.orelse)
                walk_block(stmt.finalbody)
            elif hasattr(ast, 'Match') and isinstance(stmt, ast.Match):
                for case in stmt.cases:
                    walk_block(case.body)

    walk_block(tree.body)
    return {name: tuple(dumps) for name, dumps in defs.items()}


def _changed_names_for_module(base_src, head_src, path):
    """Return set of changed/added/removed definition names, or None on parse error."""
    if base_src == head_src:
        return set()
    try:
        base_defs = (_extract_definitions(ast.parse(base_src, filename=path))
                     if base_src is not None else {})
        head_defs = (_extract_definitions(ast.parse(head_src, filename=path))
                     if head_src is not None else {})
    except (SyntaxError, ValueError, TypeError):
        return None
    return {name for name in set(base_defs) | set(head_defs)
            if base_defs.get(name) != head_defs.get(name)}


def _referenced_names(source, path):
    """Identifier names referenced in a test module source."""
    try:
        tree = ast.parse(source, filename=path)
    except (SyntaxError, ValueError, TypeError):
        return set(re.findall(r'[A-Za-z_][A-Za-z0-9_]*', source))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.update(alias.name.split('.'))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _DOTTED_NAME.fullmatch(node.value) is not None:
                names.update(node.value.split('.'))
    return names


def _git_reader(root, deadline_at, monotonic_fn):
    """Build (list_files, read_file) backed by git in root under deadline_at."""
    root_str = str(root)
    tree_cache = {}
    verified_revs = set()

    def remaining_timeout():
        left = deadline_at - monotonic_fn()
        if left <= 0:
            raise TimeoutError('deadline reached')
        return min(_CALL_TIMEOUT_SECONDS, left)

    def ensure_rev(rev):
        if rev in verified_revs or rev in tree_cache:
            return
        proc = subprocess.run(
            ['git', '-C', root_str, 'rev-parse', '--verify', f'{rev}^{{tree}}'],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=remaining_timeout(), check=False)
        if proc.returncode != 0:
            raise OSError(f'git rev-parse failed for {rev}')
        verified_revs.add(rev)

    def list_files(rev):
        if rev in tree_cache:
            return tree_cache[rev]
        proc = subprocess.run(
            ['git', '-C', root_str, 'ls-tree', '-r', '-z', '--name-only', rev],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=remaining_timeout(), check=False)
        if proc.returncode != 0:
            raise OSError('git ls-tree failed')
        files = [name for name in proc.stdout.decode('utf-8', 'surrogateescape').split('\0')
                 if name]
        tree_cache[rev] = files
        return files

    def read_file(rev, path):
        if rev in tree_cache and path not in tree_cache[rev]:
            return None
        if rev not in tree_cache:
            ensure_rev(rev)
            exists = subprocess.run(
                ['git', '-C', root_str, 'cat-file', '-e', f'{rev}:{path}'],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=remaining_timeout(), check=False)
            if exists.returncode != 0:
                return None
        proc = subprocess.run(
            ['git', '-C', root_str, 'show', f'{rev}:{path}'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=remaining_timeout(), check=False)
        if proc.returncode != 0:
            raise OSError(f'git show failed for {path}')
        return proc.stdout.decode('utf-8', 'surrogateescape')

    return list_files, read_file


def default_repo_root():
    """Repository root of the running llmtool checkout."""
    return str(Path(__file__).resolve().parents[3])


def pinned_test_modules(
    *,
    base_sha,
    head_sha,
    changed_paths=None,
    read_file=None,
    list_files=None,
    root=None,
    profile=None,
    deadline=None,
    monotonic=None,
):
    """Return (sorted_test_stems, None) or (None, PINNED_TESTS_INCOMPLETE).

    Pure apart from the injected repository reader (``read_file`` and
    ``list_files``, or git under ``root`` when omitted) and clock.
    """
    resolved = _validated_profile(profile)
    if resolved is None:
        return None, PINNED_TESTS_INCOMPLETE
    if not _valid_rev(base_sha) or not _valid_rev(head_sha):
        return None, PINNED_TESTS_INCOMPLETE

    monotonic_fn = time.monotonic if monotonic is None else monotonic
    deadline_at = (monotonic_fn() + PRECISE_SEARCH_MAX_SECONDS
                   if deadline is None else deadline)

    def timed_out():
        return monotonic_fn() >= deadline_at

    if timed_out():
        return None, PINNED_TESTS_INCOMPLETE

    if read_file is None or list_files is None:
        if type(root) is not str or not root:
            return None, PINNED_TESTS_INCOMPLETE
        git_list, git_read = _git_reader(root, deadline_at, monotonic_fn)
        if list_files is None:
            list_files = git_list
        if read_file is None:
            read_file = git_read

    if changed_paths is not None:
        prod_paths = sorted({
            p for p in changed_paths if _is_production_python(resolved, p)})
        if not prod_paths:
            return (), None
    else:
        try:
            if timed_out():
                return None, PINNED_TESTS_INCOMPLETE
            base_files = set(list_files(base_sha))
            if timed_out():
                return None, PINNED_TESTS_INCOMPLETE
            head_files = set(list_files(head_sha))
        except Exception:
            return None, PINNED_TESTS_INCOMPLETE
        prod_paths = sorted({
            p for p in (base_files | head_files)
            if _is_production_python(resolved, p)})
        if not prod_paths:
            return (), None

    changed_names = set()
    for path in prod_paths:
        if timed_out():
            return None, PINNED_TESTS_INCOMPLETE
        try:
            base_src = read_file(base_sha, path)
            if timed_out():
                return None, PINNED_TESTS_INCOMPLETE
            head_src = read_file(head_sha, path)
        except Exception:
            return None, PINNED_TESTS_INCOMPLETE
        if base_src is None and head_src is None:
            continue
        if (base_src is not None and type(base_src) is not str) or (
                head_src is not None and type(head_src) is not str):
            return None, PINNED_TESTS_INCOMPLETE
        diff = _changed_names_for_module(base_src, head_src, path)
        if diff is None:
            return None, PINNED_TESTS_INCOMPLETE
        changed_names.update(diff)

    if not changed_names:
        return (), None

    if timed_out():
        return None, PINNED_TESTS_INCOMPLETE
    try:
        head_tracked = list(list_files(head_sha))
    except Exception:
        return None, PINNED_TESTS_INCOMPLETE

    test_candidates = []
    seen_paths = set()
    for path in sorted(head_tracked):
        if path in seen_paths:
            continue
        seen_paths.add(path)
        stem = _unittest_stem(resolved, path)
        if stem is not None:
            test_candidates.append((stem, path))

    pinned = set()
    for stem, path in test_candidates:
        if timed_out():
            return None, PINNED_TESTS_INCOMPLETE
        try:
            test_src = read_file(head_sha, path)
        except Exception:
            return None, PINNED_TESTS_INCOMPLETE
        if test_src is None:
            continue
        if type(test_src) is not str:
            return None, PINNED_TESTS_INCOMPLETE
        if _referenced_names(test_src, path) & changed_names:
            pinned.add(stem)

    return tuple(sorted(pinned)), None
