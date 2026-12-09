"""Safe, read-only access to the A13.1 registration files.

The registry and per-project trust paths are named by
``project_paths.registry_paths``.  This module reads those paths with the
file checks of the existing trust loader: a no-follow directory walk, a
regular file owned by the current user with no group or world write bits,
one link, the 16 KiB cap and change detection across the read.  It decodes
strict UTF-8 and parses the registry as strict JSON (duplicate keys and
non-finite constants refused) before passing the document to the existing
``project_key.check_registry`` check.  It validates no trust document,
writes nothing and takes no lock.

An absent registry or project trust file is not an error: the readers
return ``None``.  Every refusal carries a fixed ``TRUST_*`` or
``PROJECT_*`` code only; no path or content is included.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from typing import NamedTuple

from llmtool import trust
from llmtool.project_key import (
    PROJECT_KEY_INVALID,
    PROJECT_REGISTRY_INVALID,
    check_registry,
)
from llmtool.project_paths import registry_paths

MAX_FILE_BYTES = trust.MAX_TRUST_BYTES

READER_REFUSAL_CODES = frozenset({
    "TRUST_ANCESTOR_INVALID",
    "TRUST_CHANGED_DURING_READ",
    "TRUST_DIRECTORY_NOT_PRIVATE",
    "TRUST_FILE_NOT_PRIVATE",
    "TRUST_HOME_INVALID",
    "TRUST_INSIDE_WORKTREE",
    "TRUST_MALFORMED",
    "TRUST_TOO_LARGE",
    "TRUST_UNSUPPORTED_PLATFORM",
    PROJECT_KEY_INVALID,
    PROJECT_REGISTRY_INVALID,
})

_FLAGS_DIR = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) |
              getattr(os, "O_NOFOLLOW", 0))
_FLAGS_FILE = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) |
               getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))

# The registry path does not depend on the key; the helper requires a valid
# key to build the tuple, so a fixed valid probe key is used for that path.
_REGISTRY_PROBE_KEY = "a"


class RegistryRead(NamedTuple):
    """The registry bytes, parsed document and SHA-256 of those bytes."""

    raw: bytes
    document: dict
    sha256: str


class ProjectTrustRead(NamedTuple):
    """A project trust file's bytes and the SHA-256 of those bytes."""

    raw: bytes
    sha256: str


def _home_text(home):
    try:
        value = os.fspath(home)
    except TypeError:
        trust._fail("TRUST_HOME_INVALID")
    if (type(value) is not str or not os.path.isabs(value) or
            os.path.normpath(value) != value or "\x00" in value):
        trust._fail("TRUST_HOME_INVALID")
    return value


def _read_path(path, private_tail):
    """Read one file below ``path`` or return ``None`` when it is absent.

    ``private_tail`` is the number of trailing directories that must be
    owner-only ``0700`` directories.  Every other failure raises a sanitized
    :class:`llmtool.trust.TrustError`.
    """
    if not trust._HAS_DIR_FD_SUPPORT or os.name != "posix":
        trust._fail("TRUST_UNSUPPORTED_PLATFORM")
    try:
        uid = os.geteuid()
    except AttributeError:
        trust._fail("TRUST_UNSUPPORTED_PLATFORM")

    parts = [part for part in path.parts if part not in ("", "/")]
    if not parts:
        trust._fail("TRUST_ANCESTOR_INVALID")
    first_private = len(parts) - 1 - private_tail

    try:
        fd = os.open("/", _FLAGS_DIR)
    except OSError:
        trust._fail("TRUST_ANCESTOR_INVALID")
    open_fds = [fd]
    try:
        trust._check_directory(fd, uid, "TRUST_ANCESTOR_INVALID")
        _reject_worktree(fd)
        for index, part in enumerate(parts[:-1]):
            try:
                child = os.open(part, _FLAGS_DIR, dir_fd=fd)
            except FileNotFoundError:
                return None
            except OSError:
                trust._fail("TRUST_ANCESTOR_INVALID")
            open_fds.append(child)
            os.close(fd)
            open_fds.remove(fd)
            fd = child
            trust._check_directory(fd, uid, "TRUST_ANCESTOR_INVALID",
                                   private=index >= first_private)
            _reject_worktree(fd)

        try:
            file_fd = os.open(parts[-1], _FLAGS_FILE, dir_fd=fd)
        except FileNotFoundError:
            return None
        except OSError:
            trust._fail("TRUST_FILE_NOT_PRIVATE")
        open_fds.append(file_fd)

        before = os.fstat(file_fd)
        mode = stat.S_IMODE(before.st_mode)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != uid or
                mode & 0o022 or before.st_nlink != 1):
            trust._fail("TRUST_FILE_NOT_PRIVATE")
        if before.st_size < 1 or before.st_size > MAX_FILE_BYTES:
            trust._fail("TRUST_TOO_LARGE")

        raw = os.read(file_fd, MAX_FILE_BYTES + 1)
        after = os.fstat(file_fd)
        try:
            path_info = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
        except OSError:
            trust._fail("TRUST_CHANGED_DURING_READ")
        identity = lambda info: (info.st_dev, info.st_ino, info.st_uid,
                                 info.st_mode, info.st_nlink, info.st_size,
                                 info.st_mtime_ns, info.st_ctime_ns)
        if (len(raw) != before.st_size or identity(before) != identity(after) or
                identity(before) != identity(path_info)):
            trust._fail("TRUST_CHANGED_DURING_READ")
        return raw
    except trust.TrustError:
        raise
    except (TypeError, NotImplementedError):
        trust._fail("TRUST_UNSUPPORTED_PLATFORM")
    except OSError:
        trust._fail("TRUST_ANCESTOR_INVALID")
    finally:
        for item in reversed(open_fds):
            try:
                os.close(item)
            except OSError:
                pass


def _reject_worktree(fd):
    try:
        os.stat(".git", dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError:
        trust._fail("TRUST_ANCESTOR_INVALID")
    trust._fail("TRUST_INSIDE_WORKTREE")


def _decode_strict(raw):
    if raw.startswith(b"\xef\xbb\xbf"):
        trust._fail("TRUST_MALFORMED")
    try:
        return raw.decode("utf-8")
    except UnicodeError:
        trust._fail("TRUST_MALFORMED")


def read_registry(home):
    """Return the registry bytes, parsed document and sha256, or ``None``.

    The registry is refused with a fixed reader, parser or registry code
    when it is unsafe, oversized, changing, not strict UTF-8, not strict
    JSON or not a valid registry document.
    """
    home = _home_text(home)
    path = registry_paths(home, _REGISTRY_PROBE_KEY)[1]
    raw = _read_path(path, private_tail=1)
    if raw is None:
        return None
    text = _decode_strict(raw)
    try:
        trust._check_json_nesting(text)
        document = json.loads(text, object_pairs_hook=trust._pairs,
                              parse_constant=trust._constant)
    except (ValueError, RecursionError):
        trust._fail("TRUST_MALFORMED")
    check_registry(document)
    return RegistryRead(raw, document, hashlib.sha256(raw).hexdigest())


def read_project_trust(home, key):
    """Return a project trust file's bytes and sha256, or ``None``.

    The key is checked by ``project_paths.registry_paths`` before any path
    is built.  The trust document is not validated here.
    """
    home = _home_text(home)
    path = registry_paths(home, key)[3]
    raw = _read_path(path, private_tail=3)
    if raw is None:
        return None
    _decode_strict(raw)
    return ProjectTrustRead(raw, hashlib.sha256(raw).hexdigest())


def projects_directory_has_entries(home):
    """Return whether the registry ``projects`` directory exists non-empty.

    An absent directory returns ``False``.  The directory is reached with
    the reader walk: no symlink is followed, ``llmtool`` and ``projects``
    must be owner-only ``0700`` directories, and a directory inside a
    worktree is refused.  Unsafe or unreadable paths raise the readers'
    fixed codes.  No entry name is returned and nothing is written.
    """
    home = _home_text(home)
    # The trust path is projects/<key>/trust.json; go up two directories to
    # reach the registry's ``projects`` directory itself.
    path = registry_paths(home, _REGISTRY_PROBE_KEY)[3].parent.parent
    if not trust._HAS_DIR_FD_SUPPORT or os.name != "posix":
        trust._fail("TRUST_UNSUPPORTED_PLATFORM")
    try:
        uid = os.geteuid()
    except AttributeError:
        trust._fail("TRUST_UNSUPPORTED_PLATFORM")

    parts = [part for part in path.parts if part not in ("", "/")]
    if not parts:
        trust._fail("TRUST_ANCESTOR_INVALID")
    # The two trailing directories are llmtool and projects.
    first_private = len(parts) - 2

    try:
        fd = os.open("/", _FLAGS_DIR)
    except OSError:
        trust._fail("TRUST_ANCESTOR_INVALID")
    open_fds = [fd]
    try:
        trust._check_directory(fd, uid, "TRUST_ANCESTOR_INVALID")
        _reject_worktree(fd)
        for index, part in enumerate(parts):
            # O_NOFOLLOW is the primary guard, but check the entry itself so a
            # platform that follows a directory symlink despite that flag still
            # refuses it here instead of listing the link target.
            try:
                entry_info = os.stat(part, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                return False
            except OSError:
                trust._fail("TRUST_ANCESTOR_INVALID")
            if stat.S_ISLNK(entry_info.st_mode):
                trust._fail("TRUST_ANCESTOR_INVALID")
            try:
                child = os.open(part, _FLAGS_DIR, dir_fd=fd)
            except FileNotFoundError:
                return False
            except OSError:
                trust._fail("TRUST_ANCESTOR_INVALID")
            open_fds.append(child)
            os.close(fd)
            open_fds.remove(fd)
            fd = child
            trust._check_directory(fd, uid, "TRUST_ANCESTOR_INVALID",
                                   private=index >= first_private)
            _reject_worktree(fd)
        return bool(os.listdir(fd))
    except trust.TrustError:
        raise
    except (TypeError, NotImplementedError):
        trust._fail("TRUST_UNSUPPORTED_PLATFORM")
    except OSError:
        trust._fail("TRUST_ANCESTOR_INVALID")
    finally:
        for item in reversed(open_fds):
            try:
                os.close(item)
            except OSError:
                pass


__all__ = ["MAX_FILE_BYTES", "ProjectTrustRead", "READER_REFUSAL_CODES",
           "RegistryRead", "projects_directory_has_entries",
           "read_project_trust", "read_registry"]
