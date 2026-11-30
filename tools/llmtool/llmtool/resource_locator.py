"""Bounded, fail-closed resolver for packaged and source-tree resources."""

from __future__ import annotations

import os
from pathlib import Path
import stat

from .errors import LLMToolError

AMBIGUOUS_RESOURCE_CODE = 'RESOURCE_AMBIGUOUS'
MAX_RESOURCE_BYTES = 1024 * 1024


class ResourceLocatorError(LLMToolError):
    """Raised when a resource cannot be safely and unambiguously located."""

    def __init__(self, code, message='resource lookup refused; details omitted'):
        super().__init__(message)
        self.code = code


def _validate_resource_name(resource_name):
    if (type(resource_name) is not str or not resource_name or
            '\x00' in resource_name or '/' in resource_name or '\\' in resource_name or
            resource_name in ('.', '..')):
        return False
    return True


def _read_regular_file(path, missing_code, max_bytes):
    """Read one regular, non-symlink file with bounded size and TOCTOU checks.

    Returns ``None`` if ``path`` does not exist, or ``bytes`` if it is a valid
    regular non-symlink file. Refuses with ``missing_code`` on symlinks,
    non-regular files, oversize files, or files that change during the read.
    """
    try:
        before_path = path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise ResourceLocatorError(missing_code) from None
    if stat.S_ISLNK(before_path.st_mode) or not stat.S_ISREG(before_path.st_mode):
        raise ResourceLocatorError(missing_code)

    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError:
        raise ResourceLocatorError(missing_code) from None

    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > max_bytes:
            raise ResourceLocatorError(missing_code)
        chunks = []
        remaining = max_bytes + 1
        while remaining:
            chunk = os.read(fd, min(4096, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b''.join(chunks)
        after = os.fstat(fd)
    except ResourceLocatorError:
        raise
    except OSError:
        raise ResourceLocatorError(missing_code) from None
    finally:
        os.close(fd)

    try:
        after_path = path.lstat()
    except OSError:
        raise ResourceLocatorError(missing_code) from None

    identity = lambda info: (info.st_dev, info.st_ino, info.st_mode,
                             info.st_nlink, info.st_size, info.st_mtime_ns,
                             info.st_ctime_ns)
    if (len(raw) > max_bytes or identity(before) != identity(after) or
            (before.st_dev, before.st_ino) != (after_path.st_dev, after_path.st_ino)):
        raise ResourceLocatorError(missing_code)
    return raw


def script_candidate_dirs(module_file, subdir='scripts'):
    """Return ordered candidate directories: source layout first, package data second."""
    if not isinstance(module_file, (str, os.PathLike)):
        raise ValueError('module_file must be a path')
    module_fspath = os.fspath(module_file)
    if type(module_fspath) is not str:
        raise ValueError('module_file must be a str or str PathLike')
    if not _validate_resource_name(subdir):
        raise ValueError('subdir must be a single directory name')
    module_path = Path(os.path.abspath(module_fspath))
    source_dir = module_path.parent.parent / subdir
    package_dir = module_path.parent / subdir
    if source_dir == package_dir:
        return (source_dir,)
    return (source_dir, package_dir)


def locate_resource(
    resource_name,
    candidate_dirs,
    missing_code,
    *,
    ambiguous_code=AMBIGUOUS_RESOURCE_CODE,
    max_bytes=MAX_RESOURCE_BYTES,
):
    """Locate one regular, non-symlink file across ordered candidate directories.

    Tries each directory in ``candidate_dirs`` in order. Returns the ``Path``
    of the first regular, non-symlink file found. If another candidate
    directory also contains ``resource_name`` with different contents, raises
    ``ResourceLocatorError(ambiguous_code)``. If no candidate directory contains
    a valid file, raises ``ResourceLocatorError(missing_code)``.
    """
    if type(missing_code) is not str or not missing_code:
        raise ValueError('missing_code must be a non-empty string')
    if type(ambiguous_code) is not str or not ambiguous_code:
        raise ValueError('ambiguous_code must be a non-empty string')
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError('max_bytes must be a non-negative integer')
    if not _validate_resource_name(resource_name):
        raise ResourceLocatorError(missing_code)
    if isinstance(candidate_dirs, (str, bytes, os.PathLike)):
        raise ValueError('candidate_dirs must be a sequence of directories')

    seen_dirs = []
    for entry in candidate_dirs:
        if not isinstance(entry, (str, os.PathLike)):
            raise ValueError('each candidate directory must be a path')
        entry_fspath = os.fspath(entry)
        if type(entry_fspath) is not str:
            raise ValueError('each candidate directory must be a str or str PathLike')
        abs_dir = Path(os.path.abspath(entry_fspath))
        if abs_dir not in seen_dirs:
            seen_dirs.append(abs_dir)

    found_path = None
    found_raw = None
    for directory in seen_dirs:
        try:
            dir_stat = directory.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            raise ResourceLocatorError(missing_code) from None
        if stat.S_ISLNK(dir_stat.st_mode) or not stat.S_ISDIR(dir_stat.st_mode):
            raise ResourceLocatorError(missing_code)

        candidate = directory / resource_name
        raw = _read_regular_file(candidate, missing_code, max_bytes)
        if raw is None:
            continue
        if found_path is None:
            found_path = candidate
            found_raw = raw
        elif raw != found_raw:
            raise ResourceLocatorError(ambiguous_code)

    if found_path is None:
        raise ResourceLocatorError(missing_code)
    return found_path
