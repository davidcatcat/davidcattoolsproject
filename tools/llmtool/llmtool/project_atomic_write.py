"""Exclusive project-directory creation and atomic project-file writes.

Implements the second and third bullets of section 2.3 of
docs/design/a13-1-registration-trust-design.md. An existing directory or
file is never adopted: a caller that finds one must resolve it itself.
"""

from __future__ import annotations

import os
from pathlib import Path
import secrets
import stat


class ProjectWriteError(Exception):
    """A project directory or file could not be created safely."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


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
        flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) |
                 getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
        descriptor = os.open(path, flags)
        os.fchmod(descriptor, 0o700)
        info = os.fstat(descriptor)
        if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700:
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
    renamed into place; the destination directory is then synced. On failure
    the temporary file is removed and, unless the failure comes from the
    final directory sync, the destination is left unchanged.
    """
    path = Path(path)
    parent = path.parent
    temporary = parent / (".project." + secrets.token_hex(12))
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL |
             getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    descriptor = None
    try:
        descriptor = os.open(temporary, flags, 0o600)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=True) as stream:
            descriptor = None
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory_flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) |
                           getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
        directory_descriptor = os.open(parent, directory_flags)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    except OSError:
        raise ProjectWriteError("PROJECT_WRITE_FAILED") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            temporary.unlink()
        except OSError:
            pass
    return path
