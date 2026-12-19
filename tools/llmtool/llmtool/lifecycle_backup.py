"""Per-user lifecycle backup creation and read-only verification.

Reuses ``lifecycle_inventory.inventory_per_user_files`` and
``user_config_paths.user_config_dir`` to snapshot present per-user
configuration files into a unique, atomically published backup set under
``lifecycle-backups`` with mode ``0700`` directories and ``0600`` files,
and to verify a backup set read-only.

Neither function prints or returns file content, deletes any earlier
backup set, or modifies any per-user file.
"""

from __future__ import annotations

from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from posixpath import join as posix_join
import secrets
import shutil
import stat
from typing import Mapping

from . import lifecycle_inventory as li
from .user_config_paths import user_config_dir

__all__ = (
    'BACKUPS_DIR_NAME',
    'CHECK_BACKUP_DIR_INVALID',
    'CHECK_EXTRA_FILE',
    'CHECK_FILE_DIGEST_MISMATCH',
    'CHECK_FILE_INVALID',
    'CHECK_FILE_MISSING',
    'CHECK_FILE_SIZE_MISMATCH',
    'CHECK_MANIFEST_INVALID',
    'CHECK_MANIFEST_MISSING',
    'CHECK_OK',
    'CODE_BACKUP_SOURCE_INVALID',
    'DIR_MODE',
    'FILE_MODE',
    'MANIFEST_FILE',
    'MANIFEST_SCHEMA_VERSION',
    'LifecycleBackupError',
    'check_backup_set',
    'create_backup_set',
)

BACKUPS_DIR_NAME = 'lifecycle-backups'
MANIFEST_FILE = 'manifest.json'
MANIFEST_SCHEMA_VERSION = 1

DIR_MODE = 0o700
FILE_MODE = 0o600

CODE_BACKUP_SOURCE_INVALID = 'BACKUP_SOURCE_INVALID'

CHECK_OK = 'OK'
CHECK_BACKUP_DIR_INVALID = 'BACKUP_DIR_INVALID'
CHECK_MANIFEST_MISSING = 'MANIFEST_MISSING'
CHECK_MANIFEST_INVALID = 'MANIFEST_INVALID'
CHECK_FILE_MISSING = 'FILE_MISSING'
CHECK_FILE_INVALID = 'FILE_INVALID'
CHECK_FILE_SIZE_MISMATCH = 'FILE_SIZE_MISMATCH'
CHECK_FILE_DIGEST_MISMATCH = 'FILE_DIGEST_MISMATCH'
CHECK_EXTRA_FILE = 'EXTRA_FILE'

_ALLOWED_SOURCE_STATES = frozenset((
    li.STATE_ABSENT,
    li.STATE_VERSIONED,
    li.STATE_UNVERSIONED,
))
_PRESENT_SOURCE_STATES = frozenset((
    li.STATE_VERSIONED,
    li.STATE_UNVERSIONED,
))
_MANIFEST_TOP_KEYS = frozenset(('schema_version', 'files'))
_MANIFEST_ENTRY_KEYS = frozenset(('name', 'state', 'schema_version', 'size', 'sha256'))
_HEX_CHARS = frozenset('0123456789abcdef')
_MAX_MANIFEST_BYTES = li.MAX_FILE_BYTES
_READ_CHUNK_BYTES = 65536


class LifecycleBackupError(OSError):
    """Raised when a per-user configuration directory or file is unreadable or refused.

    The fixed ``code`` attribute carries ``CODE_BACKUP_SOURCE_INVALID`` and
    never includes any file content.
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _is_owned_by_current_user(info: os.stat_result) -> bool:
    if not hasattr(os, 'geteuid'):
        return True
    return info.st_uid == os.geteuid()


def _is_usable_existing_dir(path: str) -> bool:
    """Return True when ``path`` is an existing user-owned real directory."""
    info = os.lstat(path)
    return (
        not stat.S_ISLNK(info.st_mode)
        and stat.S_ISDIR(info.st_mode)
        and _is_owned_by_current_user(info)
    )


def _read_regular_file_bytes(path: str, max_bytes: int) -> tuple[str, bytes | None]:
    """Read up to ``max_bytes`` from a regular, user-owned, non-symlink file."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return 'missing', None
    except OSError:
        return 'invalid', None

    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return 'invalid', None
    if not _is_owned_by_current_user(info):
        return 'invalid', None
    if info.st_size > max_bytes:
        return 'invalid', None

    flags = (
        os.O_RDONLY
        | getattr(os, 'O_NOFOLLOW', 0)
        | getattr(os, 'O_NONBLOCK', 0)
        | getattr(os, 'O_CLOEXEC', 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError:
        return 'invalid', None

    try:
        finfo = os.fstat(fd)
        if not stat.S_ISREG(finfo.st_mode) or not _is_owned_by_current_user(finfo):
            return 'invalid', None
        if finfo.st_size > max_bytes:
            return 'invalid', None

        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, max_bytes + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                return 'invalid', None
        return 'ok', b''.join(chunks)
    except OSError:
        return 'invalid', None
    finally:
        os.close(fd)


def _ensure_dir_mode(path: str) -> None:
    """Ensure ``path`` and any newly created parents exist with mode ``0700``."""
    missing: list[str] = []
    cur = path
    while cur and not os.path.lexists(cur):
        missing.append(cur)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent

    if os.path.lexists(cur) and not _is_usable_existing_dir(cur):
        raise LifecycleBackupError(CODE_BACKUP_SOURCE_INVALID)

    for target in reversed(missing):
        os.mkdir(target, DIR_MODE)
        os.chmod(target, DIR_MODE)


def _write_file_0600(path: str, data: bytes) -> None:
    """Create ``path`` exclusively with mode ``0600``, write ``data``, and flush."""
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, 'O_CLOEXEC', 0)
    )
    fd = os.open(path, flags, FILE_MODE)
    try:
        view = memoryview(data)
        written = 0
        while written < len(data):
            written += os.write(fd, view[written:])
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(path, FILE_MODE)


def _fsync_dir(path: str) -> None:
    """Best-effort directory fsync before atomic rename."""
    flags = os.O_RDONLY | getattr(os, 'O_CLOEXEC', 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _unique_backup_name() -> str:
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    return f'{stamp}-{secrets.token_hex(8)}'


def create_backup_set(
    env: Mapping[str, str],
    home: str | os.PathLike[str],
) -> str:
    """Create a complete, verified backup set of present per-user files.

    Resolves the per-user configuration directory via
    ``user_config_paths.user_config_dir`` and inspects files via
    ``lifecycle_inventory.inventory_per_user_files``.  When every file in
    the inventory is ``absent``, ``versioned``, or ``unversioned``, each
    present file is copied byte for byte into a new uniquely named folder
    under ``<config_dir>/lifecycle-backups`` alongside ``manifest.json``.
    Directories are created with mode ``0700`` and files with mode ``0600``,
    built under a temporary name and renamed only after all writes are
    flushed.  Returns the new backup folder path.

    Raises ``LifecycleBackupError(CODE_BACKUP_SOURCE_INVALID)`` without
    writing anything if the configuration directory or any per-user file is
    unreadable or refused.
    """
    home_str = os.fspath(home)
    config_dir = user_config_dir(env, home_str)
    entries = li.inventory_per_user_files(env, home_str)

    for entry in entries:
        if entry.state not in _ALLOWED_SOURCE_STATES:
            raise LifecycleBackupError(CODE_BACKUP_SOURCE_INVALID)

    try:
        if os.path.lexists(config_dir) and not _is_usable_existing_dir(config_dir):
            raise LifecycleBackupError(CODE_BACKUP_SOURCE_INVALID)
        backups_dir = posix_join(config_dir, BACKUPS_DIR_NAME)
        if os.path.lexists(backups_dir) and not _is_usable_existing_dir(backups_dir):
            raise LifecycleBackupError(CODE_BACKUP_SOURCE_INVALID)
    except OSError as exc:
        raise LifecycleBackupError(CODE_BACKUP_SOURCE_INVALID) from exc

    # Read and hash all present files before creating any backup directory
    # so a late unreadable/refused file leaves nothing written on disk.
    copied_payloads: list[tuple[li.PerUserFileStatus, bytes, str]] = []
    for entry in entries:
        if entry.state not in _PRESENT_SOURCE_STATES:
            continue
        status, raw = _read_regular_file_bytes(entry.path, li.MAX_FILE_BYTES)
        if status != 'ok' or raw is None:
            raise LifecycleBackupError(CODE_BACKUP_SOURCE_INVALID)
        digest = hashlib.sha256(raw).hexdigest()
        copied_payloads.append((entry, raw, digest))

    manifest_obj = {
        'schema_version': MANIFEST_SCHEMA_VERSION,
        'files': [
            {
                'name': entry.name,
                'state': entry.state,
                'schema_version': entry.schema_version,
                'size': len(raw),
                'sha256': digest,
            }
            for entry, raw, digest in copied_payloads
        ],
    }
    manifest_bytes = (
        json.dumps(manifest_obj, indent=2, sort_keys=False) + '\n'
    ).encode('utf-8')

    tmp_dir: str | None = None
    try:
        _ensure_dir_mode(config_dir)
        _ensure_dir_mode(backups_dir)

        tmp_dir = posix_join(backups_dir, f'.tmp-{secrets.token_hex(8)}')
        os.mkdir(tmp_dir, DIR_MODE)
        os.chmod(tmp_dir, DIR_MODE)

        for entry, raw, _digest in copied_payloads:
            _write_file_0600(posix_join(tmp_dir, entry.name), raw)

        _write_file_0600(posix_join(tmp_dir, MANIFEST_FILE), manifest_bytes)
        _fsync_dir(tmp_dir)

        for _ in range(8):
            final_dir = posix_join(backups_dir, _unique_backup_name())
            if not os.path.lexists(final_dir):
                os.rename(tmp_dir, final_dir)
                tmp_dir = None
                _fsync_dir(backups_dir)
                return final_dir

        raise LifecycleBackupError(CODE_BACKUP_SOURCE_INVALID)
    except LifecycleBackupError:
        raise
    except OSError as exc:
        raise LifecycleBackupError(CODE_BACKUP_SOURCE_INVALID) from exc
    finally:
        if tmp_dir is not None and os.path.lexists(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)


def _parse_manifest(raw: bytes) -> list[dict] | None:
    if raw.startswith(b'\xef\xbb\xbf'):
        return None
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        return None
    if not li._json_depth_within(text, 16):
        return None
    try:
        doc = json.loads(
            text,
            object_pairs_hook=li._unique_pairs,
            parse_constant=li._refuse_constant,
        )
    except (ValueError, RecursionError):
        return None

    if type(doc) is not dict or set(doc.keys()) != _MANIFEST_TOP_KEYS:
        return None
    version = doc['schema_version']
    if type(version) is not int or version != MANIFEST_SCHEMA_VERSION:
        return None
    files = doc['files']
    if type(files) is not list:
        return None

    seen_names: set[str] = set()
    for item in files:
        if type(item) is not dict or set(item.keys()) != _MANIFEST_ENTRY_KEYS:
            return None
        name = item['name']
        if type(name) is not str or name not in li.PER_USER_FILES or name in seen_names:
            return None
        seen_names.add(name)

        state = item['state']
        if state not in _PRESENT_SOURCE_STATES:
            return None
        item_version = item['schema_version']
        if state == li.STATE_VERSIONED:
            if type(item_version) is not int:
                return None
        else:
            if item_version is not None:
                return None

        size = item['size']
        if type(size) is not int or size < 0:
            return None

        digest = item['sha256']
        if (
            type(digest) is not str
            or len(digest) != 64
            or any(ch not in _HEX_CHARS for ch in digest)
        ):
            return None

    return files


def _verify_copied_file(path: str, expected_size: int, expected_digest: str) -> str:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return CHECK_FILE_MISSING
    except OSError:
        return CHECK_FILE_INVALID

    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return CHECK_FILE_INVALID
    if not _is_owned_by_current_user(info):
        return CHECK_FILE_INVALID
    if info.st_size != expected_size:
        return CHECK_FILE_SIZE_MISMATCH

    flags = (
        os.O_RDONLY
        | getattr(os, 'O_NOFOLLOW', 0)
        | getattr(os, 'O_NONBLOCK', 0)
        | getattr(os, 'O_CLOEXEC', 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENXIO):
            return CHECK_FILE_INVALID
        return CHECK_FILE_INVALID

    try:
        finfo = os.fstat(fd)
        if not stat.S_ISREG(finfo.st_mode) or not _is_owned_by_current_user(finfo):
            return CHECK_FILE_INVALID
        if finfo.st_size != expected_size:
            return CHECK_FILE_SIZE_MISMATCH

        hasher = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, _READ_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > expected_size:
                return CHECK_FILE_SIZE_MISMATCH
            hasher.update(chunk)

        if total != expected_size:
            return CHECK_FILE_SIZE_MISMATCH
        if hasher.hexdigest() != expected_digest:
            return CHECK_FILE_DIGEST_MISMATCH
        return CHECK_OK
    except OSError:
        return CHECK_FILE_INVALID
    finally:
        os.close(fd)


def check_backup_set(backup_dir: str | os.PathLike[str]) -> str:
    """Check a backup set folder read-only and return a fixed status code.

    Verifies that ``backup_dir`` is a user-owned directory, ``manifest.json``
    is valid, every listed file is present, regular, user-owned, and matches
    its recorded size and SHA-256 digest, and no extra entry is present.
    Returns ``CHECK_OK`` or a fixed failure code per mismatch kind.
    """
    dir_path = os.fspath(backup_dir)
    try:
        if not _is_usable_existing_dir(dir_path):
            return CHECK_BACKUP_DIR_INVALID
        entries_in_dir = os.listdir(dir_path)
    except OSError:
        return CHECK_BACKUP_DIR_INVALID

    manifest_path = posix_join(dir_path, MANIFEST_FILE)
    read_status, manifest_raw = _read_regular_file_bytes(
        manifest_path, _MAX_MANIFEST_BYTES
    )
    if read_status == 'missing':
        return CHECK_MANIFEST_MISSING
    if read_status != 'ok' or manifest_raw is None:
        return CHECK_MANIFEST_INVALID

    listed_files = _parse_manifest(manifest_raw)
    if listed_files is None:
        return CHECK_MANIFEST_INVALID

    for item in listed_files:
        result = _verify_copied_file(
            posix_join(dir_path, item['name']),
            item['size'],
            item['sha256'],
        )
        if result != CHECK_OK:
            return result

    expected_names = {MANIFEST_FILE} | {item['name'] for item in listed_files}
    if set(entries_in_dir) != expected_names:
        return CHECK_EXTRA_FILE

    return CHECK_OK
