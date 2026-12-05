"""Exclusive project-directory creation and atomic project-file writes.

Implements the second and third bullets of section 2.3 of
docs/design/a13-1-registration-trust-design.md.

The existing helpers in ``trust_cli.py`` are not reused because they do not
meet those bullets exactly:

- ``_atomic_replace`` unconditionally unlinks its temporary path in a
  ``finally`` block. If ``os.open(..., O_CREAT | O_EXCL)`` fails because that
  path already exists, the pre-existing entry is deleted, so a name collision
  removes a file the helper did not create.
- ``_atomic_create`` links the temporary file into place instead of renaming
  it, so it misses the rename rule.
- ``_create_private_directory`` accepts an existing owner-only directory
  instead of creating one exclusively, so it can adopt an orphan.
"""

from __future__ import annotations

import os
from pathlib import Path
import secrets
import stat


class ProjectWriteError(Exception):
    """A project directory or file could not be created safely.

    ``replaced`` is ``True`` only when ``write_project_file`` failed after the
    rename had already put the new file in place (opening or syncing the
    destination directory failed).  The code stays ``PROJECT_WRITE_FAILED`` in
    both cases, so callers that only catch the error see no change; a caller
    whose rename is a commit point reads ``replaced`` to tell "nothing
    replaced" from "replaced, durability not confirmed".
    """

    def __init__(self, code: str, replaced: bool = False):
        super().__init__(code)
        self.code = code
        self.replaced = replaced


def create_project_directory(path):
    """Create *path* exclusively as an owner-only (0700) directory.

    An existing entry, including an orphan project directory or a symlink,
    is left untouched and reported as PROJECT_DIRECTORY_EXISTS.
    """
    path = Path(path)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        raise ProjectWriteError("PROJECT_DIRECTORY_EXISTS") from None
    except OSError:
        raise ProjectWriteError("PROJECT_DIRECTORY_NOT_PRIVATE") from None

    descriptor = None
    try:
        # mkdir applies the process umask, so restore the required mode before
        # opening the new directory without following links.
        os.chmod(path, 0o700)
        flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) |
                 getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
        descriptor = os.open(path, flags)
        os.fchmod(descriptor, 0o700)
        info = os.fstat(descriptor)
        if (not stat.S_ISDIR(info.st_mode) or
                stat.S_IMODE(info.st_mode) != 0o700 or
                info.st_uid != os.geteuid()):
            raise ProjectWriteError("PROJECT_DIRECTORY_NOT_PRIVATE")
    except ProjectWriteError:
        raise
    except OSError:
        raise ProjectWriteError("PROJECT_DIRECTORY_NOT_PRIVATE") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
    return path


def write_project_file(path, raw):
    """Write *raw* to *path* atomically through an exclusive 0600 temporary file.

    The temporary file is created in the destination directory, synced, and
    renamed into place; the destination directory is then synced. A temporary
    path that already exists is never removed. On failure the temporary file
    this call created is removed and, unless the failure comes from opening or
    syncing the destination directory after the rename, the destination is
    left unchanged.  That one case raises with ``replaced`` set to ``True``.
    """
    path = Path(path)
    parent = path.parent
    temporary = parent / (".project." + secrets.token_hex(12))
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL |
             getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    descriptor = None
    created = False
    replaced = False
    try:
        descriptor = os.open(temporary, flags, 0o600)
        created = True
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=True) as stream:
            descriptor = None
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        created = False
        replaced = True
        directory_flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) |
                           getattr(os, "O_NOFOLLOW", 0) |
                           getattr(os, "O_CLOEXEC", 0))
        directory_descriptor = os.open(parent, directory_flags)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    except OSError:
        raise ProjectWriteError("PROJECT_WRITE_FAILED",
                                replaced=replaced) from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if created:
            try:
                temporary.unlink()
            except OSError:
                pass
    return path
