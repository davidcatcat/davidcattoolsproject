"""Per-user npm install record storage and validation (A13.4 section 7).

Stores the installed package's authoritative ``name``, ``version``, and
``integrity`` (``sha512-<base64>``) in a private JSON file under the user
configuration directory resolved by :mod:`llmtool.user_config_paths`.

All writes use :mod:`llmtool.project_atomic_write` for owner-only permissions
and atomic replacement. No network, npm, or Git calls are performed, and
refusals expose only fixed error codes without repeating input or stored
values.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
from pathlib import Path
import secrets
import stat

from llmtool.npm_integrity import parse_npm_integrity
from llmtool.project_atomic_write import (
    ProjectWriteError,
    create_project_directory,
    write_project_file,
)
from llmtool.user_config_paths import UserConfigDirError, user_config_dir

__all__ = (
    'INSTALL_RECORD_DIRECTORY_NOT_PRIVATE',
    'INSTALL_RECORD_FILENAME',
    'INSTALL_RECORD_INVALID_INTEGRITY',
    'INSTALL_RECORD_INVALID_JSON',
    'INSTALL_RECORD_INVALID_NAME',
    'INSTALL_RECORD_INVALID_SHAPE',
    'INSTALL_RECORD_INVALID_UTF8',
    'INSTALL_RECORD_INVALID_VERSION',
    'INSTALL_RECORD_NOT_REGULAR_FILE',
    'INSTALL_RECORD_SYMLINK',
    'INSTALL_RECORD_TOO_LARGE',
    'INSTALL_RECORD_UNREADABLE',
    'INSTALL_RECORD_UNSAFE_TARGET',
    'INSTALL_RECORD_WRITE_FAILED',
    'InstallRecordError',
    'MAX_FIELD_LENGTH',
    'MAX_RECORD_BYTES',
    'install_record_path',
    'read_install_record',
    'write_install_record',
)

INSTALL_RECORD_FILENAME = 'install-record.json'
MAX_FIELD_LENGTH = 256
MAX_RECORD_BYTES = 4096

INSTALL_RECORD_INVALID_NAME = 'INSTALL_RECORD_INVALID_NAME'
INSTALL_RECORD_INVALID_VERSION = 'INSTALL_RECORD_INVALID_VERSION'
INSTALL_RECORD_INVALID_INTEGRITY = 'INSTALL_RECORD_INVALID_INTEGRITY'
INSTALL_RECORD_DIRECTORY_NOT_PRIVATE = 'INSTALL_RECORD_DIRECTORY_NOT_PRIVATE'
INSTALL_RECORD_UNSAFE_TARGET = 'INSTALL_RECORD_UNSAFE_TARGET'
INSTALL_RECORD_WRITE_FAILED = 'INSTALL_RECORD_WRITE_FAILED'
INSTALL_RECORD_SYMLINK = 'INSTALL_RECORD_SYMLINK'
INSTALL_RECORD_NOT_REGULAR_FILE = 'INSTALL_RECORD_NOT_REGULAR_FILE'
INSTALL_RECORD_TOO_LARGE = 'INSTALL_RECORD_TOO_LARGE'
INSTALL_RECORD_INVALID_UTF8 = 'INSTALL_RECORD_INVALID_UTF8'
INSTALL_RECORD_INVALID_JSON = 'INSTALL_RECORD_INVALID_JSON'
INSTALL_RECORD_INVALID_SHAPE = 'INSTALL_RECORD_INVALID_SHAPE'
INSTALL_RECORD_UNREADABLE = 'INSTALL_RECORD_UNREADABLE'

_EXPECTED_KEYS = frozenset(('name', 'version', 'integrity'))


class InstallRecordError(Exception):
    """An install record could not be validated, written, or read safely."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _resolve_env_and_home(env, home):
    resolved_env = os.environ if env is None else env
    if home is None:
        resolved_home = resolved_env.get('HOME') or str(Path.home())
    else:
        resolved_home = str(home)
    return resolved_env, resolved_home


def install_record_path(env=None, home=None) -> Path:
    """Return the per-user install record file path without performing I/O."""
    resolved_env, resolved_home = _resolve_env_and_home(env, home)
    try:
        config_dir = user_config_dir(resolved_env, resolved_home)
    except UserConfigDirError as exc:
        raise InstallRecordError(exc.code) from None
    path = Path(config_dir)
    if not path.is_absolute():
        raise InstallRecordError(INSTALL_RECORD_DIRECTORY_NOT_PRIVATE)
    return path / INSTALL_RECORD_FILENAME


def _is_valid_text_field(value) -> bool:
    return (
        type(value) is str
        and 0 < len(value) <= MAX_FIELD_LENGTH
        and bool(value.strip())
    )


def _validate_fields(name, version, integrity) -> None:
    if not _is_valid_text_field(name):
        raise InstallRecordError(INSTALL_RECORD_INVALID_NAME)
    if not _is_valid_text_field(version):
        raise InstallRecordError(INSTALL_RECORD_INVALID_VERSION)
    if type(parse_npm_integrity(integrity)) is str:
        raise InstallRecordError(INSTALL_RECORD_INVALID_INTEGRITY)


def _open_private_directory(directory: Path) -> int:
    """Open *directory* without following symlinks and verify owner-only mode."""
    flags = (
        os.O_RDONLY
        | getattr(os, 'O_DIRECTORY', 0)
        | getattr(os, 'O_NOFOLLOW', 0)
        | getattr(os, 'O_CLOEXEC', 0)
    )
    fd = os.open(directory, flags)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or (stat.S_IMODE(info.st_mode) & 0o077) != 0
        ):
            raise InstallRecordError(INSTALL_RECORD_DIRECTORY_NOT_PRIVATE)
    except Exception:
        os.close(fd)
        raise
    return fd


def _ensure_private_directory(directory: Path) -> None:
    """Create or verify *directory* as an owner-only (0700) directory."""
    try:
        os.lstat(directory)
    except FileNotFoundError:
        try:
            directory.parent.mkdir(parents=True, exist_ok=True)
            create_project_directory(directory)
            return
        except ProjectWriteError as exc:
            if exc.code != 'PROJECT_DIRECTORY_EXISTS':
                raise InstallRecordError(
                    INSTALL_RECORD_DIRECTORY_NOT_PRIVATE
                ) from None
        except OSError:
            raise InstallRecordError(
                INSTALL_RECORD_DIRECTORY_NOT_PRIVATE
            ) from None

    try:
        fd = _open_private_directory(directory)
    except InstallRecordError:
        raise
    except OSError:
        raise InstallRecordError(
            INSTALL_RECORD_DIRECTORY_NOT_PRIVATE
        ) from None
    os.close(fd)


def _open_existing_regular_target(
    dir_fd: int,
    name: str,
) -> tuple[int, os.stat_result] | None:
    """Open an existing regular owner-owned target without following symlinks."""
    flags = (
        os.O_RDONLY
        | getattr(os, 'O_NONBLOCK', 0)
        | getattr(os, 'O_NOFOLLOW', 0)
        | getattr(os, 'O_CLOEXEC', 0)
    )
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError:
        raise InstallRecordError(INSTALL_RECORD_UNSAFE_TARGET) from None

    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise InstallRecordError(INSTALL_RECORD_UNSAFE_TARGET)
    except Exception:
        os.close(fd)
        raise
    return fd, info


def _commit_staged_target(
    dir_fd: int,
    staging_name: str,
    target_name: str,
    expected_stat: os.stat_result | None,
) -> None:
    """Atomically publish *staging_name* to *target_name* without replacing symlinks."""
    if expected_stat is None:
        try:
            os.link(
                staging_name,
                target_name,
                src_dir_fd=dir_fd,
                dst_dir_fd=dir_fd,
            )
        except FileExistsError:
            raise InstallRecordError(INSTALL_RECORD_UNSAFE_TARGET) from None
        except OSError:
            raise InstallRecordError(INSTALL_RECORD_WRITE_FAILED) from None
        try:
            os.unlink(staging_name, dir_fd=dir_fd)
        except OSError:
            raise InstallRecordError(INSTALL_RECORD_WRITE_FAILED) from None
        return

    try:
        current = os.lstat(target_name, dir_fd=dir_fd)
    except (FileNotFoundError, OSError):
        raise InstallRecordError(INSTALL_RECORD_UNSAFE_TARGET) from None

    if (
        stat.S_ISLNK(current.st_mode)
        or not stat.S_ISREG(current.st_mode)
        or current.st_uid != os.geteuid()
        or (current.st_dev, current.st_ino)
        != (expected_stat.st_dev, expected_stat.st_ino)
    ):
        raise InstallRecordError(INSTALL_RECORD_UNSAFE_TARGET)

    try:
        os.replace(
            staging_name,
            target_name,
            src_dir_fd=dir_fd,
            dst_dir_fd=dir_fd,
        )
    except OSError:
        raise InstallRecordError(INSTALL_RECORD_WRITE_FAILED) from None


def write_install_record(name, version, integrity, *, env=None, home=None) -> Path:
    """Validate and atomically write the per-user install record JSON file."""
    _validate_fields(name, version, integrity)
    target = install_record_path(env=env, home=home)

    payload = {
        'name': name,
        'version': version,
        'integrity': integrity,
    }
    raw = (json.dumps(payload, sort_keys=True, indent=2) + '\n').encode('utf-8')
    if len(raw) > MAX_RECORD_BYTES:
        raise InstallRecordError(INSTALL_RECORD_TOO_LARGE)

    _ensure_private_directory(target.parent)
    dir_fd = None
    existing_fd = None
    staging_path = None
    try:
        try:
            dir_fd = _open_private_directory(target.parent)
        except InstallRecordError:
            raise
        except OSError:
            raise InstallRecordError(
                INSTALL_RECORD_DIRECTORY_NOT_PRIVATE
            ) from None

        try:
            fcntl.flock(dir_fd, fcntl.LOCK_EX)
        except OSError:
            pass

        existing_info = _open_existing_regular_target(dir_fd, target.name)
        if existing_info is not None:
            existing_fd, expected_stat = existing_info
        else:
            expected_stat = None

        staging_path = target.parent / (
            '.' + INSTALL_RECORD_FILENAME + '.staging.' + secrets.token_hex(12)
        )
        try:
            write_project_file(staging_path, raw)
        except ProjectWriteError:
            raise InstallRecordError(INSTALL_RECORD_WRITE_FAILED) from None

        _commit_staged_target(
            dir_fd,
            staging_path.name,
            target.name,
            expected_stat,
        )
        staging_path = None
        try:
            os.fsync(dir_fd)
        except OSError:
            raise InstallRecordError(INSTALL_RECORD_WRITE_FAILED) from None
    finally:
        if staging_path is not None:
            try:
                if dir_fd is not None:
                    os.unlink(staging_path.name, dir_fd=dir_fd)
                else:
                    staging_path.unlink()
            except OSError:
                pass
        if existing_fd is not None:
            os.close(existing_fd)
        if dir_fd is not None:
            os.close(dir_fd)

    return target


def read_install_record(*, env=None, home=None) -> dict[str, str] | None:
    """Read and validate the per-user install record, or return ``None`` if absent."""
    target = install_record_path(env=env, home=home)
    dir_fd = None
    file_fd = None
    try:
        try:
            dir_fd = _open_private_directory(target.parent)
        except FileNotFoundError:
            return None
        except InstallRecordError:
            raise
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise InstallRecordError(
                    INSTALL_RECORD_DIRECTORY_NOT_PRIVATE
                ) from None
            raise InstallRecordError(
                INSTALL_RECORD_DIRECTORY_NOT_PRIVATE
            ) from None

        file_flags = (
            os.O_RDONLY
            | getattr(os, 'O_NONBLOCK', 0)
            | getattr(os, 'O_NOFOLLOW', 0)
            | getattr(os, 'O_CLOEXEC', 0)
        )
        try:
            file_fd = os.open(target.name, file_flags, dir_fd=dir_fd)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise InstallRecordError(INSTALL_RECORD_SYMLINK) from None
            raise InstallRecordError(INSTALL_RECORD_UNREADABLE) from None
    finally:
        if dir_fd is not None:
            os.close(dir_fd)

    try:
        info = os.fstat(file_fd)
        if not stat.S_ISREG(info.st_mode):
            raise InstallRecordError(INSTALL_RECORD_NOT_REGULAR_FILE)
        if (
            info.st_uid != os.geteuid()
            or (stat.S_IMODE(info.st_mode) & 0o077) != 0
        ):
            raise InstallRecordError(INSTALL_RECORD_UNREADABLE)
        if info.st_size > MAX_RECORD_BYTES:
            raise InstallRecordError(INSTALL_RECORD_TOO_LARGE)
        with os.fdopen(file_fd, 'rb', closefd=True) as stream:
            file_fd = None
            raw = stream.read(MAX_RECORD_BYTES + 1)
    except InstallRecordError:
        raise
    except OSError:
        raise InstallRecordError(INSTALL_RECORD_UNREADABLE) from None
    finally:
        if file_fd is not None:
            os.close(file_fd)

    if len(raw) > MAX_RECORD_BYTES:
        raise InstallRecordError(INSTALL_RECORD_TOO_LARGE)

    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        raise InstallRecordError(INSTALL_RECORD_INVALID_UTF8) from None

    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        raise InstallRecordError(INSTALL_RECORD_INVALID_JSON) from None

    if type(data) is not dict or set(data.keys()) != _EXPECTED_KEYS:
        raise InstallRecordError(INSTALL_RECORD_INVALID_SHAPE)
    if (
        not _is_valid_text_field(data['name'])
        or not _is_valid_text_field(data['version'])
        or type(parse_npm_integrity(data['integrity'])) is str
    ):
        raise InstallRecordError(INSTALL_RECORD_INVALID_SHAPE)

    return {
        'name': data['name'],
        'version': data['version'],
        'integrity': data['integrity'],
    }
