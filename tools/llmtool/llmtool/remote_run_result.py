"""Pure screen of a Developer run's returned file set (#3718).

Under #3718 the Claude CLI runs in a temporary directory on another host and
its changed files come back to the Mac.  That returned set is untrusted input.
Given a description of the set (for each entry its path relative to the
repository root, its kind and, for a file, its size), the Task's write paths
and the size and count bounds, this module answers either that the set may be
applied, with the accepted paths in a stable order, or one fixed refusal code.

This is a pure module: it performs no network, file, Git, process or
environment access and uses only the standard library.  The remote Developer
run (``remote_developer_run``) calls it after fetching the set and before
applying it; the test request of such a run calls it before the run's files
are tested.  The single public entry,
:func:`check_returned_set`, never raises: for any input it returns
``(code, paths)`` where ``code`` is one of the module's constants and
``paths`` is a tuple of the accepted paths on acceptance and ``()`` on any
refusal.  No answer contains an input value other than the accepted paths.
"""

import unicodedata

__all__ = [
    'ENTRY_KINDS',
    'KIND_FILE',
    'KIND_REMOVAL',
    'REFUSAL_CODES',
    'REMOTE_RESULT_ACCEPTED',
    'REMOTE_RESULT_DUPLICATE_PATH',
    'REMOTE_RESULT_FILE_TOO_LARGE',
    'REMOTE_RESULT_INVALID',
    'REMOTE_RESULT_KIND_REFUSED',
    'REMOTE_RESULT_PATH_ABSOLUTE',
    'REMOTE_RESULT_PATH_GIT_METADATA',
    'REMOTE_RESULT_PATH_MALFORMED',
    'REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS',
    'REMOTE_RESULT_PATH_PARENT_STEP',
    'REMOTE_RESULT_TOO_MANY_ENTRIES',
    'REMOTE_RESULT_TOTAL_TOO_LARGE',
    'check_returned_set',
]

# The two entry kinds that may be applied.  Any other kind (a link, a
# directory, a device, a FIFO, a socket or any other text) is refused.
KIND_FILE = 'file'
KIND_REMOVAL = 'removal'
ENTRY_KINDS = frozenset((KIND_FILE, KIND_REMOVAL))

REMOTE_RESULT_ACCEPTED = 'REMOTE_RESULT_ACCEPTED'

# Malformed input of any type or shape, including malformed bounds and write
# paths, an entry that is not a dict with exactly the expected keys, a path or
# kind that is not text, or a missing or malformed file size.
REMOTE_RESULT_INVALID = 'REMOTE_RESULT_INVALID'
# The path is not equal to any of the Task's write paths.
REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS = 'REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS'
# The path starts with '/'.
REMOTE_RESULT_PATH_ABSOLUTE = 'REMOTE_RESULT_PATH_ABSOLUTE'
# The path has a '..' step.
REMOTE_RESULT_PATH_PARENT_STEP = 'REMOTE_RESULT_PATH_PARENT_STEP'
# The path is empty or has an empty or '.' step, a backslash, a control
# character, or text that is not valid Unicode (for example a lone surrogate).
REMOTE_RESULT_PATH_MALFORMED = 'REMOTE_RESULT_PATH_MALFORMED'
# A step of the path names Git's metadata directory ('.git', any letter case),
# at any depth.
REMOTE_RESULT_PATH_GIT_METADATA = 'REMOTE_RESULT_PATH_GIT_METADATA'
# The entry kind is neither a regular file nor a removal.
REMOTE_RESULT_KIND_REFUSED = 'REMOTE_RESULT_KIND_REFUSED'
# One file is larger than the per-file bound.
REMOTE_RESULT_FILE_TOO_LARGE = 'REMOTE_RESULT_FILE_TOO_LARGE'
# The file sizes together are larger than the total bound.
REMOTE_RESULT_TOTAL_TOO_LARGE = 'REMOTE_RESULT_TOTAL_TOO_LARGE'
# The set has more entries than the count bound.
REMOTE_RESULT_TOO_MANY_ENTRIES = 'REMOTE_RESULT_TOO_MANY_ENTRIES'
# Two entries name the same path, including two paths that differ only by
# letter case or Unicode normalization.
REMOTE_RESULT_DUPLICATE_PATH = 'REMOTE_RESULT_DUPLICATE_PATH'

REFUSAL_CODES = frozenset((
    REMOTE_RESULT_INVALID,
    REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS,
    REMOTE_RESULT_PATH_ABSOLUTE,
    REMOTE_RESULT_PATH_PARENT_STEP,
    REMOTE_RESULT_PATH_MALFORMED,
    REMOTE_RESULT_PATH_GIT_METADATA,
    REMOTE_RESULT_KIND_REFUSED,
    REMOTE_RESULT_FILE_TOO_LARGE,
    REMOTE_RESULT_TOTAL_TOO_LARGE,
    REMOTE_RESULT_TOO_MANY_ENTRIES,
    REMOTE_RESULT_DUPLICATE_PATH,
))

_GIT_DIR = '.git'
_FILE_KEYS = frozenset(('path', 'kind', 'size'))
_REMOVAL_KEYS = frozenset(('path', 'kind'))
_REFUSED_KIND_KEYS = (_FILE_KEYS, _REMOVAL_KEYS)


class _Refusal(Exception):
    """Internal carrier of one fixed refusal code; never leaves the module."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _invalid():
    return _Refusal(REMOTE_RESULT_INVALID)


def _is_bound(value):
    return type(value) is int and value >= 1


def _has_bad_text(path):
    """True for a backslash, a control character or text that is not valid Unicode."""
    if '\\' in path:
        return True
    if any(ord(character) < 0x20 or 0x7f <= ord(character) <= 0x9f
           for character in path):
        return True
    try:
        path.encode('utf-8', 'strict')
    except UnicodeError:
        return True
    return False


def _path_shape_code(path):
    """Return the refusal code for a path's syntax, or None when it is well formed.

    ``path`` is a ``str``.  The order is fixed: bad text, absolute, parent
    step, empty or '.' step, Git metadata directory.
    """
    if not path or _has_bad_text(path):
        return REMOTE_RESULT_PATH_MALFORMED
    if path.startswith('/'):
        return REMOTE_RESULT_PATH_ABSOLUTE
    steps = path.split('/')
    if any(step == '..' for step in steps):
        return REMOTE_RESULT_PATH_PARENT_STEP
    if any(step in ('', '.') for step in steps):
        return REMOTE_RESULT_PATH_MALFORMED
    if any(step.casefold() == _GIT_DIR for step in steps):
        return REMOTE_RESULT_PATH_GIT_METADATA
    return None


def _write_paths(write_paths):
    """Validate the Task's write paths and return them as a frozenset.

    A write path has the shape the Developer route requires of a Task write
    path: non-empty relative text with no empty, '.' or '..' step and no
    backslash, and in addition no control character or invalid Unicode.
    """
    if type(write_paths) not in (list, tuple):
        raise _invalid()
    allowed = set()
    for path in write_paths:
        if type(path) is not str:
            raise _invalid()
        code = _path_shape_code(path)
        if code is not None and code != REMOTE_RESULT_PATH_GIT_METADATA:
            raise _invalid()
        allowed.add(path)
    return frozenset(allowed)


def _entry_fields(entry):
    """Check one entry's structure and return (path, kind, size or None)."""
    if type(entry) is not dict:
        raise _invalid()
    keys = frozenset(entry)
    path = entry.get('path')
    kind = entry.get('kind')
    if type(path) is not str or type(kind) is not str:
        raise _invalid()
    if kind == KIND_FILE:
        if keys != _FILE_KEYS:
            raise _invalid()
        size = entry['size']
        if type(size) is not int or size < 0:
            raise _invalid()
        return path, kind, size
    if kind == KIND_REMOVAL:
        if keys != _REMOVAL_KEYS:
            raise _invalid()
        return path, kind, None
    # Another kind is refused below; its keys must still be known ones.
    if keys not in _REFUSED_KIND_KEYS:
        raise _invalid()
    return path, kind, None


def _duplicate_key(path):
    return unicodedata.normalize('NFC', path).casefold()


def _check(entries, write_paths, max_file_bytes, max_total_bytes, max_entries):
    if (not _is_bound(max_file_bytes) or not _is_bound(max_total_bytes) or
            not _is_bound(max_entries)):
        raise _invalid()
    allowed = _write_paths(write_paths)
    if type(entries) not in (list, tuple):
        raise _invalid()
    if len(entries) > max_entries:
        raise _Refusal(REMOTE_RESULT_TOO_MANY_ENTRIES)
    # Structure first, so a malformed entry refuses as INVALID even when
    # another entry would give a different refusal.
    fields = [_entry_fields(entry) for entry in entries]

    seen = set()
    total = 0
    accepted = []
    for path, kind, size in fields:
        code = _path_shape_code(path)
        if code is not None:
            raise _Refusal(code)
        # The Developer route's write-scope check: in scope only when the
        # path equals one of the Task's write paths.
        if path not in allowed:
            raise _Refusal(REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS)
        if kind not in ENTRY_KINDS:
            raise _Refusal(REMOTE_RESULT_KIND_REFUSED)
        key = _duplicate_key(path)
        if key in seen:
            raise _Refusal(REMOTE_RESULT_DUPLICATE_PATH)
        seen.add(key)
        if kind == KIND_FILE:
            if size > max_file_bytes:
                raise _Refusal(REMOTE_RESULT_FILE_TOO_LARGE)
            total += size
        accepted.append(path)
    if total > max_total_bytes:
        raise _Refusal(REMOTE_RESULT_TOTAL_TOO_LARGE)
    return REMOTE_RESULT_ACCEPTED, tuple(sorted(accepted))


def check_returned_set(entries, write_paths, max_file_bytes, max_total_bytes,
                       max_entries):
    """Return ``(code, paths)`` for a returned file set; never raise.

    ``entries`` is a list or tuple of dicts.  A file entry is exactly
    ``{'path': str, 'kind': 'file', 'size': int >= 0}``; a removal entry is
    exactly ``{'path': str, 'kind': 'removal'}``.  An entry of any other kind
    (for example ``'link'``, ``'directory'`` or ``'device'``) has ``path``,
    ``kind`` and optionally ``size`` and is refused.  ``path`` is relative to
    the repository root with '/' separators.  ``write_paths`` is the Task's
    list or tuple of write paths.  ``max_file_bytes``, ``max_total_bytes`` and
    ``max_entries`` are ints of at least 1.

    On acceptance ``code`` is ``REMOTE_RESULT_ACCEPTED`` and ``paths`` holds
    every entry's path, sorted; an empty set is accepted with ``()``.  On
    refusal ``code`` is one of :data:`REFUSAL_CODES` and ``paths`` is ``()``.

    Order: malformed bounds, write paths or structure give
    ``REMOTE_RESULT_INVALID``; then the count bound; then, entry by entry in
    the given order, path syntax, Git metadata, write scope, kind, duplicate
    path and per-file bound; then the total bound.
    """
    try:
        code, paths = _check(entries, write_paths, max_file_bytes,
                             max_total_bytes, max_entries)
    except _Refusal as refusal:
        code, paths = refusal.code, ()
    except Exception:  # Fail closed: no other exception leaves the module.
        return REMOTE_RESULT_INVALID, ()
    if code in REFUSAL_CODES:
        return code, ()
    if (code == REMOTE_RESULT_ACCEPTED and type(paths) is tuple and
            all(type(path) is str for path in paths)):
        return code, paths
    return REMOTE_RESULT_INVALID, ()
