"""Deterministic release-build helper for the npm Python core tree."""

from __future__ import annotations

import argparse
import fnmatch
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys

# Guide pages packed into one folder inside the package so relative links work.
_GUIDE_FILES = (
    'ai-pm-for-your-project.md',
    'a13-first-project-task.md',
    'a13-project-refusals.md',
    'a13-github-checks.md',
    'optional-user-settings.md',
    'ai-program-sign-in.md',
    'install-guide.md',
)

ALLOWLIST_PATTERNS = (
    'llmtool/**/*.py',
    'llmtool/board_web/board.css',
    'llmtool/board_web/board.html',
    'llmtool/board_web/board.js',
    'llmtool/project_cards/*.md',
    'llmtool/skills/*/SKILL.md',
    'scripts/claude_bg_dispatch.py',
    'scripts/d6_worktree_lifecycle.py',
    'treeguard/treeguard/**/*.py',
    'docs/guides/ai-pm-for-your-project.md',
    'docs/guides/a13-first-project-task.md',
    'docs/guides/a13-project-refusals.md',
    'docs/guides/a13-github-checks.md',
    'docs/guides/optional-user-settings.md',
    'docs/guides/ai-program-sign-in.md',
    'docs/guides/install-guide.md',
    'policy.json',
    'pyproject.toml',
)

# Top-level files of the source directory copied into the tree's python
# directory. policy.json sits there so repair_policy_limits.policy_path finds it
# in the directory above the packed llmtool package (#3094); pyproject.toml sits
# there so llmtool._source_version finds it in the directory above the package.
_TOP_LEVEL_FILES = ('policy.json', 'pyproject.toml')

_EXCLUDED_DIR_NAMES = frozenset(('__pycache__', 'tests', 'build', 'dist'))
_EXCLUDED_DIR_SUFFIXES = ('.egg-info',)
_REQUIRED_FILES = (
    'llmtool/__init__.py',
    'llmtool/project_cards/common-core.md',
    'llmtool/project_cards/developer.md',
    'llmtool/project_cards/reviewer.md',
    'llmtool/project_cards/formal-verdict.md',
    'llmtool/project_cards/debug.md',
    'llmtool/project_cards/debug-report.md',
    'scripts/claude_bg_dispatch.py',
    'scripts/d6_worktree_lifecycle.py',
    'treeguard/treeguard/__init__.py',
    'treeguard/treeguard/__main__.py',
    'docs/guides/ai-pm-for-your-project.md',
    'docs/guides/a13-first-project-task.md',
    'docs/guides/a13-project-refusals.md',
    'docs/guides/a13-github-checks.md',
    'docs/guides/optional-user-settings.md',
    'docs/guides/ai-program-sign-in.md',
    'docs/guides/install-guide.md',
    'policy.json',
    'pyproject.toml',
)
_TREEGUARD_PACKAGE_DIR = 'treeguard/treeguard'
_DOCS_GUIDES_DIR = 'docs/guides'
_FILE_MODE = 0o644
_DIR_MODE = 0o755

COMMIT_REFUSED_CODE = 'BUILD_TREE_COMMIT_REFUSED'
_HEX_DIGITS = frozenset('0123456789abcdef')
_OBJECT_FORMAT_LENGTHS = {'sha1': 40, 'sha256': 64}
_REGULAR_MODES = frozenset(('100644', '100755'))


class BuildTreeError(ValueError):
    """Raised when source or output validation fails for build_tree."""


class CommitBuildError(BuildTreeError):
    """Raised when an exact commit cannot be read and built exactly."""

    code = COMMIT_REFUSED_CODE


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
        if ((candidate / 'HEAD').is_file() and
                (candidate / 'objects').is_dir() and
                (candidate / 'refs').is_dir()):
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


def _collect_tree_files(base, logical_prefix):
    _require_real_dir(base, f'source {logical_prefix} directory')

    collected = []
    stack = [(base, tuple(PurePosixPath(logical_prefix).parts))]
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


def _collect_top_level_files(root_dir):
    """Return the present top-level allowlisted files; a missing one is skipped.

    A missing file is refused later by the required-file check in build_tree.
    """
    collected = []
    for name in _TOP_LEVEL_FILES:
        path = root_dir / name
        info = _lstat_or_none(path)
        if info is None:
            continue
        if stat.S_ISLNK(info.st_mode):
            raise BuildTreeError(f'symlinks are refused: {path}')
        if not stat.S_ISREG(info.st_mode):
            raise BuildTreeError(f'unsupported file type in source tree: {path}')
        if _matches_allowlist(name):
            collected.append((name, path))
    return collected


def _dest_relative_path(src_rel_posix):
    if src_rel_posix.startswith('scripts/'):
        return f'python/llmtool/{src_rel_posix}'
    if src_rel_posix.startswith(_DOCS_GUIDES_DIR + '/'):
        name = src_rel_posix[len(_DOCS_GUIDES_DIR) + 1:]
        return f'python/llmtool/guides/{name}'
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


def _run_git(repo_root, args, input_bytes=None):
    env = dict(os.environ)
    env['GIT_NO_REPLACE_OBJECTS'] = '1'
    env['GIT_OPTIONAL_LOCKS'] = '0'
    try:
        return subprocess.run(
            ['git', '-C', str(repo_root), *args],
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
        )
    except OSError as exc:
        raise CommitBuildError('cannot run git to read the commit') from exc


def _commit_hex_length(repo_root):
    proc = _run_git(repo_root, ['rev-parse', '--show-object-format'])
    if proc.returncode != 0:
        return 40
    name = proc.stdout.strip().decode('ascii', 'replace')
    length = _OBJECT_FORMAT_LENGTHS.get(name)
    if length is None:
        raise CommitBuildError(f'unsupported object format: {name}')
    return length


def _require_exact_commit(repo_root, commit):
    if not isinstance(commit, str):
        raise CommitBuildError('commit must be an exact full commit id')
    normalized = commit.lower()
    length = _commit_hex_length(repo_root)
    if len(normalized) != length or not set(normalized) <= _HEX_DIGITS:
        raise CommitBuildError('commit must be an exact full commit id')
    proc = _run_git(repo_root, ['cat-file', '-t', normalized])
    if proc.returncode != 0:
        raise CommitBuildError(f'commit is unknown: {normalized}')
    if proc.stdout.strip() != b'commit':
        raise CommitBuildError(f'object is not a commit: {normalized}')
    return normalized


def _commit_source_prefix(repo_root, source_resolved):
    try:
        relative = source_resolved.relative_to(repo_root)
    except ValueError as exc:
        raise CommitBuildError('source directory is outside the repository') from exc
    if relative == Path('.'):
        return ''
    if any(part in ('', '.', '..') for part in relative.parts):
        raise CommitBuildError('source directory is outside the repository')
    return relative.as_posix()


def _parse_git_tree(output):
    entries = {}
    for record in output.split(b'\0'):
        if not record:
            continue
        try:
            meta, raw_path = record.split(b'\t', 1)
        except ValueError as exc:
            raise CommitBuildError('cannot parse the commit tree') from exc
        fields = meta.split(b' ')
        if len(fields) != 3:
            raise CommitBuildError('cannot parse the commit tree')
        mode, kind, oid = (field.decode('ascii') for field in fields)
        entries[os.fsdecode(raw_path)] = (mode, kind, oid)
    return entries


def _require_commit_directory(repo_root, commit, rel_path, name):
    proc = _run_git(repo_root, ['cat-file', '-t', f'{commit}:{rel_path}'])
    if proc.returncode != 0:
        raise BuildTreeError(f'source {name} directory does not exist: {rel_path}')
    if proc.stdout.strip() != b'tree':
        raise CommitBuildError(
            f'source {name} directory is not a directory in the commit: {rel_path}'
        )


def _treeguard_commit_base(prefix):
    if not prefix:
        return _TREEGUARD_PACKAGE_DIR
    parent = PurePosixPath(prefix).parent
    if parent == PurePosixPath('.'):
        return _TREEGUARD_PACKAGE_DIR
    return (parent / _TREEGUARD_PACKAGE_DIR).as_posix()


def _collect_commit_files(repo_root, source_resolved, commit):
    commit = _require_exact_commit(repo_root, commit)
    prefix = _commit_source_prefix(repo_root, source_resolved)
    source_bases = ('llmtool', 'scripts')
    git_bases = [
        f'{prefix}/{name}' if prefix else name
        for name in source_bases
    ]
    for name, git_base in zip(source_bases, git_bases):
        _require_commit_directory(repo_root, commit, git_base, name)
    treeguard_git_base = _treeguard_commit_base(prefix)
    _require_commit_directory(
        repo_root, commit, treeguard_git_base, _TREEGUARD_PACKAGE_DIR
    )
    _require_commit_directory(
        repo_root, commit, _DOCS_GUIDES_DIR, 'docs guides'
    )
    git_top_level = [
        f'{prefix}/{name}' if prefix else name
        for name in _TOP_LEVEL_FILES
    ]

    proc = _run_git(
        repo_root,
        ['ls-tree', '-r', '-t', '-z', '--full-tree', commit, '--',
         *git_bases, treeguard_git_base, _DOCS_GUIDES_DIR, *git_top_level],
    )
    if proc.returncode != 0:
        raise CommitBuildError('cannot read the commit tree')

    raw_entries = _parse_git_tree(proc.stdout)
    prefix_token = f'{prefix}/' if prefix else ''
    treeguard_token = f'{treeguard_git_base}/'
    entries = {}
    for path, entry in raw_entries.items():
        if path.startswith(treeguard_token):
            rel_path = (
                f'{_TREEGUARD_PACKAGE_DIR}/'
                f'{path[len(treeguard_token):]}'
            )
        elif path.startswith(_DOCS_GUIDES_DIR + '/'):
            rel_path = path
        elif prefix_token:
            if path == prefix:
                continue
            if not path.startswith(prefix_token):
                continue
            rel_path = path[len(prefix_token):]
        else:
            rel_path = path
        entries[rel_path] = entry

    children = {}
    for path, (mode, kind, oid) in entries.items():
        parts = PurePosixPath(path).parts
        if not parts or any(part in ('', '.', '..') for part in parts):
            raise CommitBuildError(f'unsafe path in commit: {path}')
        parent = PurePosixPath(path).parent.as_posix()
        if parent == '.':
            parent = ''
        children.setdefault(parent, []).append((parts[-1], path, mode, kind, oid))

    collected = []
    stack = [*source_bases, _TREEGUARD_PACKAGE_DIR, _DOCS_GUIDES_DIR]
    while stack:
        current = stack.pop()
        for name, rel_path, mode, kind, oid in sorted(
            children.get(current, ()), key=lambda item: item[0]
        ):
            if kind == 'tree':
                if _is_excluded_dir(name):
                    continue
                stack.append(rel_path)
            elif kind == 'blob' and mode in _REGULAR_MODES:
                if _matches_allowlist(rel_path):
                    collected.append((rel_path, oid))
            else:
                raise CommitBuildError(f'non-regular entry in commit: {rel_path}')

    # A missing top-level file is refused later by the required-file check.
    for name in _TOP_LEVEL_FILES:
        entry = entries.get(name)
        if entry is None:
            continue
        mode, kind, oid = entry
        if kind != 'blob' or mode not in _REGULAR_MODES:
            raise CommitBuildError(f'non-regular entry in commit: {name}')
        if _matches_allowlist(name):
            collected.append((name, oid))
    return collected


def _read_commit_blobs(repo_root, oids):
    unique_oids = sorted(set(oids))
    if not unique_oids:
        return {}
    request = ''.join(f'{oid}\n' for oid in unique_oids).encode('ascii')
    proc = _run_git(repo_root, ['cat-file', '--batch'], input_bytes=request)
    if proc.returncode != 0:
        raise CommitBuildError('cannot read the commit files')

    result = {}
    data = proc.stdout
    position = 0
    for oid in unique_oids:
        newline = data.find(b'\n', position)
        if newline < 0:
            raise CommitBuildError('cannot read the commit files')
        header = data[position:newline].split(b' ')
        if len(header) != 3 or header[1] != b'blob':
            raise CommitBuildError(f'commit entry is not a regular file: {oid}')
        try:
            size = int(header[2])
        except ValueError as exc:
            raise CommitBuildError('cannot read the commit files') from exc
        start = newline + 1
        end = start + size
        if end > len(data) or data[end:end + 1] != b'\n':
            raise CommitBuildError('cannot read the commit files')
        result[oid] = data[start:end]
        position = end + 1
    return result


def build_tree(source_dir, output_dir, commit=None):
    """Copy the allowlisted Python core, helper scripts, policy.json and pyproject.toml into output_dir/python.

    With ``commit`` given, read only that exact commit's stored files from the
    repository that holds ``source_dir``; the working tree is not read. Returns
    the sorted list of relative POSIX paths written under output_dir.
    """
    source_path = Path(source_dir)
    output_path = Path(output_dir)

    if commit is None:
        _require_real_dir(source_path, 'source directory')
        source_resolved = source_path.resolve()
        _validate_output_dir(output_path, source_resolved)

        treeguard_root = source_path.parent / 'treeguard'
        _require_real_dir(treeguard_root, 'source treeguard directory')
        guides_root = source_resolved.parents[1] / 'docs' / 'guides'
        matched = []
        matched.extend(_collect_tree_files(source_path / 'llmtool', 'llmtool'))
        matched.extend(_collect_tree_files(source_path / 'scripts', 'scripts'))
        matched.extend(
            _collect_tree_files(
                treeguard_root / 'treeguard', _TREEGUARD_PACKAGE_DIR
            )
        )
        matched.extend(_collect_tree_files(guides_root, _DOCS_GUIDES_DIR))
        matched.extend(_collect_top_level_files(source_path))
        matched_by_src = {src_rel: src_file for src_rel, src_file in matched}
    else:
        source_resolved = source_path.resolve()
        repo_root = _find_repo_root(source_resolved)
        if repo_root is None:
            raise CommitBuildError('source directory is not inside a git repository')
        repo_root = repo_root.resolve()
        _validate_output_dir(output_path, source_resolved)

        matched = _collect_commit_files(repo_root, source_resolved, commit)
        matched_by_src = {src_rel: oid for src_rel, oid in matched}

    for required in _REQUIRED_FILES:
        if required not in matched_by_src:
            raise BuildTreeError(f'required source file missing: {required}')

    copy_plan = sorted(
        ((_dest_relative_path(src_rel), ref) for src_rel, ref in matched),
        key=lambda item: item[0],
    )

    if commit is None:
        payloads = [
            (dst_rel, _read_regular_bytes(src_file))
            for dst_rel, src_file in copy_plan
        ]
    else:
        blobs = _read_commit_blobs(repo_root, [oid for _, oid in copy_plan])
        payloads = [(dst_rel, blobs[oid]) for dst_rel, oid in copy_plan]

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


def build_tree_from_commit(source_dir, commit, output_dir):
    """Build output_dir from one exact commit of the repository holding source_dir."""
    return build_tree(source_dir, output_dir, commit=commit)


def main(argv=None):
    """CLI wrapper for build_tree."""
    parser = argparse.ArgumentParser(
        description='Copy the allowlisted Python core tree for npm packaging.'
    )
    parser.add_argument('source_dir', help='Path to the repository tools/llmtool directory')
    parser.add_argument('output_dir', help='Empty or absent output directory outside the repo')
    parser.add_argument(
        '--commit',
        metavar='COMMIT',
        help='Exact full commit id to build from instead of the working tree',
    )
    args = parser.parse_args(argv)

    try:
        written = build_tree(args.source_dir, args.output_dir, commit=args.commit)
    except (BuildTreeError, OSError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1

    for rel_path in written:
        print(rel_path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
