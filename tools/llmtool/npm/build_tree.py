"""Deterministic release-build helper for the npm Python core tree."""

from __future__ import annotations

import argparse
import fnmatch
import os
from pathlib import Path, PurePosixPath
import stat
import sys

ALLOWLIST_PATTERNS = (
    'llmtool/**/*.py',
    'llmtool/skills/*/SKILL.md',
    'scripts/claude_bg_dispatch.py',
    'scripts/d6_worktree_lifecycle.py',
)

_EXCLUDED_DIR_NAMES = frozenset(('__pycache__', 'tests', 'build', 'dist'))
_EXCLUDED_DIR_SUFFIXES = ('.egg-info',)
_REQUIRED_FILES = (
    'llmtool/__init__.py',
    'scripts/claude_bg_dispatch.py',
    'scripts/d6_worktree_lifecycle.py',
)
_FILE_MODE = 0o644
_DIR_MODE = 0o755


class BuildTreeError(ValueError):
    """Raised when source or output validation fails for build_tree."""


def _lstat_or_none(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise BuildTreeError(f'cannot stat path: {path}') from exc


def _require_real_dir(path, label):
    info = _lstat_or_none(path)
    if info is None:
        raise BuildTreeError(f'{label} does not exist: {path}')
    if stat.S_ISLNK(info.st_mode):
        raise BuildTreeError(f'{label} must not be a symlink: {path}')
    if not stat.S_ISDIR(info.st_mode):
        raise BuildTreeError(f'{label} is not a directory: {path}')


def _find_repo_root(source_resolved):
    for candidate in (source_resolved, *source_resolved.parents):
        if (candidate / '.git').exists():
            return candidate
    return None


def _is_within(path, root):
    return path == root or root in path.parents


def _validate_output_dir(output_path, source_resolved):
    info = _lstat_or_none(output_path)
    if info is not None:
        if stat.S_ISLNK(info.st_mode):
            raise BuildTreeError(f'output directory must not be a symlink: {output_path}')
        if not stat.S_ISDIR(info.st_mode):
            raise BuildTreeError(f'output path exists and is not a directory: {output_path}')
        if any(output_path.iterdir()):
            raise BuildTreeError(f'output directory must be empty: {output_path}')

    output_resolved = output_path.resolve()
    repo_root = _find_repo_root(source_resolved)
    boundary = repo_root if repo_root is not None else source_resolved
    if _is_within(output_resolved, boundary) or _is_within(source_resolved, output_resolved):
        raise BuildTreeError(
            f'output directory must be outside the repository tree: {output_path}'
        )


def _match_segments(parts, pattern_parts):
    if not pattern_parts:
        return not parts
    head = pattern_parts[0]
    if head == '**':
        if _match_segments(parts, pattern_parts[1:]):
            return True
        if parts:
            return _match_segments(parts[1:], pattern_parts)
        return False
    if not parts:
        return False
    if fnmatch.fnmatchcase(parts[0], head):
        return _match_segments(parts[1:], pattern_parts[1:])
    return False


def _matches_allowlist(rel_posix):
    parts = PurePosixPath(rel_posix).parts
    return any(
        _match_segments(parts, PurePosixPath(pattern).parts)
        for pattern in ALLOWLIST_PATTERNS
    )


def _is_excluded_dir(name):
    return name in _EXCLUDED_DIR_NAMES or name.endswith(_EXCLUDED_DIR_SUFFIXES)


def _collect_tree_files(root_dir, subdir_name):
    base = root_dir / subdir_name
    _require_real_dir(base, f'source {subdir_name} directory')

    collected = []
    stack = [(base, (subdir_name,))]
    while stack:
        current_dir, rel_parts = stack.pop()
        with os.scandir(current_dir) as entries:
            sorted_entries = sorted(entries, key=lambda entry: entry.name)
        for entry in sorted_entries:
            entry_path = Path(entry.path)
            if entry.is_symlink():
                raise BuildTreeError(f'symlinks are refused: {entry_path}')
            if entry.is_dir(follow_symlinks=False):
                if _is_excluded_dir(entry.name):
                    continue
                stack.append((entry_path, rel_parts + (entry.name,)))
            elif entry.is_file(follow_symlinks=False):
                rel_posix = '/'.join(rel_parts + (entry.name,))
                if _matches_allowlist(rel_posix):
                    collected.append((rel_posix, entry_path))
            else:
                raise BuildTreeError(f'unsupported file type in source tree: {entry_path}')
    return collected


def _dest_relative_path(src_rel_posix):
    if src_rel_posix.startswith('scripts/'):
        return f'python/llmtool/{src_rel_posix}'
    return f'python/{src_rel_posix}'


def _read_regular_bytes(path):
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise BuildTreeError(f'source path is not a regular file: {path}')
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        return b''.join(chunks)
    finally:
        os.close(fd)


def build_tree(source_dir, output_dir):
    """Copy the allowlisted Python core and helper scripts into output_dir/python.

    Returns the sorted list of relative POSIX paths written under output_dir.
    """
    source_path = Path(source_dir)
    output_path = Path(output_dir)

    _require_real_dir(source_path, 'source directory')
    source_resolved = source_path.resolve()
    _validate_output_dir(output_path, source_resolved)

    matched = []
    matched.extend(_collect_tree_files(source_path, 'llmtool'))
    matched.extend(_collect_tree_files(source_path, 'scripts'))

    matched_by_src = {src_rel: src_file for src_rel, src_file in matched}
    for required in _REQUIRED_FILES:
        if required not in matched_by_src:
            raise BuildTreeError(f'required source file missing: {required}')

    copy_plan = sorted(
        ((_dest_relative_path(src_rel), src_file) for src_rel, src_file in matched),
        key=lambda item: item[0],
    )

    payloads = [(dst_rel, _read_regular_bytes(src_file)) for dst_rel, src_file in copy_plan]

    output_path.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
    written = []
    for dst_rel, data in payloads:
        dst_file = output_path / dst_rel
        dst_file.parent.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
        with open(dst_file, 'wb') as handle:
            handle.write(data)
        os.chmod(dst_file, _FILE_MODE)
        written.append(dst_rel)

    return written


def main(argv=None):
    """CLI wrapper for build_tree."""
    parser = argparse.ArgumentParser(
        description='Copy the allowlisted Python core tree for npm packaging.'
    )
    parser.add_argument('source_dir', help='Path to the repository tools/llmtool directory')
    parser.add_argument('output_dir', help='Empty or absent output directory outside the repo')
    args = parser.parse_args(argv)

    try:
        written = build_tree(args.source_dir, args.output_dir)
    except (BuildTreeError, OSError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1

    for rel_path in written:
        print(rel_path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
