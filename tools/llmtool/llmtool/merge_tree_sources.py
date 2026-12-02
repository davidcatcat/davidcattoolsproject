"""Python sources of a PR head merged onto main, read privately (#3210, C-3210c).

read_merged_python_sources(root, main_sha, head_sha) returns either
MergedSources (path -> text of every Python file under tools/llmtool in the
clean merge tree) or MergeConflict (the conflict paths). It changes no ref,
index, worktree, config or object of the repository.

The merge and every read run in one private repository lifetime of
task_completion_part3._private_git_repository: no merge config, drivers or
attributes apply, repository objects are read-only alternates, and the merge
tree and merged blobs stay private and are deleted at the end. Four Git
commands run through task_completion._git, whatever the file count: the
objects path, merge-tree, ls-tree and one show of every distinct blob. Files
come from the merged tree only, never from a checkout. A limit breach, a
non-UTF-8 file, a bad SHA or any Git failure raises LLMToolError with one of
the fixed refusal codes below, never a partial map.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from types import MappingProxyType
from typing import Mapping

from . import task_completion, task_completion_part3
from .errors import LLMToolError

SOURCE_ROOT = 'tools/llmtool/'
SOURCE_SUFFIX = '.py'
# Sized for the real tree (#3210 repair): at the reviewed HEAD tools/llmtool holds
# 1,062 Python files, 20.7 MB in all, the largest 699 KB. Each bound keeps
# several times that headroom and still caps memory (one show holds all blobs).
MAX_FILES = 8192
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_TOTAL_BYTES = 96 * 1024 * 1024
_MERGE_OUTPUT_LIMIT = 1024 * 1024
_LISTING_LIMIT = 8 * 1024 * 1024

SHA_INVALID = 'MERGE_TREE_SOURCES_SHA_INVALID'
LIMIT_EXCEEDED = 'MERGE_TREE_SOURCES_LIMIT_EXCEEDED'
SOURCE_INVALID = 'MERGE_TREE_SOURCES_SOURCE_INVALID'
GIT_FAILED = 'MERGE_TREE_SOURCES_GIT_FAILED'
REFUSAL_CODES = frozenset({SHA_INVALID, LIMIT_EXCEEDED, SOURCE_INVALID, GIT_FAILED})

_REGULAR_MODES = ('100644', '100755')
_ENTRY = re.compile(r'(\d{6}) ([a-z]+) ([0-9a-f]{40}) +(\d+|-)\t(.+)', re.DOTALL)


@dataclass(frozen=True)
class MergedSources:
    """The clean merge: path -> text, in path order."""
    sources: Mapping[str, str]


@dataclass(frozen=True)
class MergeConflict:
    """The merge conflicts; paths are sorted and unique."""
    paths: tuple


def _refusal(code):
    error = LLMToolError('Merged sources are unavailable; details omitted')
    error.completion_code = code
    return error


def _text(data):
    try:
        return data.decode('utf-8', 'strict')
    except UnicodeError:
        raise _refusal(SOURCE_INVALID) from None


def _merge(run, main_sha, head_sha):
    """Return (tree, conflict paths); the merge objects stay private."""
    raw, status = run(('merge-tree', '--write-tree', '--name-only', '--no-messages',
                       '-z', main_sha, head_sha),
                      limit=_MERGE_OUTPUT_LIMIT, allow_exit_1=True, return_exit_code=True)
    fields = _text(raw).split('\x00')
    if (len(fields) < 2 or task_completion._HEX40.fullmatch(fields[0]) is None or
            fields[-1] != '' or any(not path for path in fields[1:-1]) or
            (status == 0) != (len(fields) == 2)):
        raise _refusal(GIT_FAILED)
    return fields[0], tuple(sorted(set(fields[1:-1])))


def _listing(run, tree):
    """Return {path: (blob sha, size)} of the Python files in the merged tree."""
    raw = run(('ls-tree', '-r', '-l', '-z', tree, '--', SOURCE_ROOT.rstrip('/')),
              limit=_LISTING_LIMIT)
    items = _text(raw).split('\x00')
    if items[-1] != '':
        raise _refusal(GIT_FAILED)
    files = {}
    for item in items[:-1]:
        entry = _ENTRY.fullmatch(item)
        if entry is None:
            raise _refusal(GIT_FAILED)
        mode, kind, sha, size, path = entry.groups()
        if not path.startswith(SOURCE_ROOT) or not path.endswith(SOURCE_SUFFIX):
            continue
        if kind != 'blob' or mode not in _REGULAR_MODES or size == '-' or path in files:
            raise _refusal(SOURCE_INVALID)
        files[path] = (sha, int(size))
    return files


def _check_bounds(files):
    if len(files) > MAX_FILES:
        raise _refusal(LIMIT_EXCEEDED)
    total = 0
    for _sha, size in files.values():
        total += size
        if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise _refusal(LIMIT_EXCEEDED)


def _contents(run, files):
    """Read every distinct blob with one show; split by the listed sizes."""
    sizes = {}
    for sha, size in files.values():
        if sizes.setdefault(sha, size) != size:
            raise _refusal(GIT_FAILED)
    if not sizes:
        return {}
    expected = sum(sizes.values())
    data = run(('show', '--no-textconv', *sizes, '--'), limit=expected)
    if len(data) != expected:
        raise _refusal(GIT_FAILED)
    contents, offset = {}, 0
    for sha, size in sizes.items():
        contents[sha] = data[offset:offset + size]
        offset += size
    return contents


def _read(run, main_sha, head_sha):
    tree, conflicts = _merge(run, main_sha, head_sha)
    if conflicts:
        return MergeConflict(paths=conflicts)
    files = _listing(run, tree)
    _check_bounds(files)
    contents = _contents(run, files)
    texts = {}
    sources = {}
    for path in sorted(files):
        sha = files[path][0]
        if sha not in texts:
            texts[sha] = _text(contents[sha])
        sources[path] = texts[sha]
    return MergedSources(sources=MappingProxyType(sources))


def read_merged_python_sources(root, main_sha, head_sha):
    """Return MergedSources or MergeConflict for head_sha merged onto main_sha."""
    if any(type(sha) is not str or task_completion._HEX40.fullmatch(sha) is None
           for sha in (main_sha, head_sha)):
        raise _refusal(SHA_INVALID)
    try:
        with task_completion_part3._private_git_repository(root) as run:
            return _read(run, main_sha, head_sha)
    except LLMToolError as error:
        if getattr(error, 'completion_code', None) in REFUSAL_CODES:
            raise
        raise _refusal(GIT_FAILED) from None
    except Exception:
        raise _refusal(GIT_FAILED) from None
