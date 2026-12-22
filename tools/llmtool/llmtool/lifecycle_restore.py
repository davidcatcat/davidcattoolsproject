"""Per-user lifecycle backup restoration.

Reuses ``lifecycle_backup.check_backup_set``,
``lifecycle_backup.create_backup_set``, and
``user_config_paths.user_config_dir`` to validate a backup set under
``lifecycle-backups``, snapshot the current per-user files before any
modification, and atomically restore each listed per-user file with mode
``0600``.

Never deletes a per-user file outside the manifest or any backup set.
"""

from __future__ import annotations

import hashlib
import os
from posixpath import basename as posix_basename
from posixpath import dirname as posix_dirname
from posixpath import join as posix_join
from posixpath import normpath as posix_normpath
import secrets
import stat
from typing import Mapping

from . import lifecycle_backup as lb
from . import lifecycle_inventory as li
from . import project_files_read
from .user_config_paths import user_config_dir

__all__ = (
    'CODE_RESTORE_SOURCE_INVALID',
    'LifecycleRestoreError',
    'restore_backup_set',
    'restore_backup_set_with_report',
)

CODE_RESTORE_SOURCE_INVALID = 'RESTORE_SOURCE_INVALID'


class LifecycleRestoreError(OSError):
    """Raised when a backup set cannot be validated or restored.

    The fixed ``code`` attribute carries ``CODE_RESTORE_SOURCE_INVALID`` and
    never includes any file content.
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _atomic_replace_0600(config_dir: str, target_path: str, data: bytes) -> None:
    """Write ``data`` to a temp file in ``config_dir`` with mode ``0600``, flush, and move."""
    tmp_path = posix_join(config_dir, f'.tmp-restore-{secrets.token_hex(8)}')
    try:
        lb._write_file_0600(tmp_path, data)
        os.replace(tmp_path, target_path)
        tmp_path = ''
    finally:
        if tmp_path and os.path.lexists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def restore_backup_set(
    env: Mapping[str, str],
    home: str | os.PathLike[str],
    backup_dir: str | os.PathLike[str],
) -> str:
    """Restore per-user llmtool files from a verified backup set.

    Returns the path of the pre-restore backup set.  See
    ``restore_backup_set_with_report`` for the full contract.
    """
    return restore_backup_set_with_report(env, home, backup_dir)[0]


def _keeps_present_registry(home_str: str, config_dir: str,
                            set_registry_raw: bytes | None) -> bool:
    """Return whether the present registry list must stay as it is."""
    if set_registry_raw is None:
        return False
    home_config_dir = posix_normpath(
        posix_join(home_str, '.config', 'llmtool')
    )
    if posix_normpath(config_dir) != home_config_dir:
        return False
    try:
        present = project_files_read.read_registry(home_str)
    except Exception:
        return False
    if present is None:
        return False
    if not present.document['projects']:
        return False
    return present.raw != set_registry_raw


def restore_backup_set_with_report(
    env: Mapping[str, str],
    home: str | os.PathLike[str],
    backup_dir: str | os.PathLike[str],
) -> tuple[str, bool]:
    """Restore per-user llmtool files from a verified backup set.

    Resolves the per-user configuration directory via
    ``user_config_paths.user_config_dir`` and requires ``backup_dir`` to be
    a direct child of ``<config_dir>/lifecycle-backups`` for which
    ``lifecycle_backup.check_backup_set`` returns ``CHECK_OK``.  Raises
    ``LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID)`` without writing
    anything if the backup set is invalid, outside ``lifecycle-backups``, or
    lists any name outside ``lifecycle_inventory.PER_USER_FILES``.

    Creates a pre-restore backup set of the current per-user files via
    ``lifecycle_backup.create_backup_set`` before writing any restored file;
    if that backup fails, nothing is changed and its error code is kept.
    Each listed file is written to a temporary file in ``config_dir`` with
    mode ``0600``, flushed, and atomically moved over the target file.
    When the user configuration directory is the home default and the
    present ``registry.json`` is readable by
    ``project_files_read.read_registry``, names at least one project, and
    differs from the backup set's bytes, the present registry is kept
    unchanged and reported as kept.  Per-user files not listed in the
    manifest and existing backup sets are never deleted.  Returns the path
    of the pre-restore backup set and whether the present project list was
    kept.
    """
    home_str = os.fspath(home)
    config_dir = user_config_dir(env, home_str)
    backups_dir = posix_normpath(posix_join(config_dir, lb.BACKUPS_DIR_NAME))
    backup_path = posix_normpath(os.fspath(backup_dir))

    if (
        not backup_path
        or posix_dirname(backup_path) != backups_dir
        or posix_basename(backup_path) in ('', '.', '..')
    ):
        raise LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID)

    try:
        if not lb._is_usable_existing_dir(config_dir):
            raise LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID)
        if not lb._is_usable_existing_dir(backups_dir):
            raise LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID)
    except OSError as exc:
        if isinstance(exc, LifecycleRestoreError):
            raise
        raise LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID) from exc

    if lb.check_backup_set(backup_path) != lb.CHECK_OK:
        raise LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID)

    manifest_path = posix_join(backup_path, lb.MANIFEST_FILE)
    read_status, manifest_raw = lb._read_regular_file_bytes(
        manifest_path, lb._MAX_MANIFEST_BYTES
    )
    if read_status != 'ok' or manifest_raw is None:
        raise LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID)

    listed_files = lb._parse_manifest(manifest_raw)
    if listed_files is None:
        raise LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID)

    allowed_names = frozenset(li.PER_USER_FILES)
    restored_payloads: list[tuple[str, bytes]] = []
    seen_names: set[str] = set()
    for item in listed_files:
        name = item['name']
        if name not in allowed_names or name in seen_names:
            raise LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID)
        seen_names.add(name)

        src_path = posix_join(backup_path, name)
        file_status, raw = lb._read_regular_file_bytes(src_path, li.MAX_FILE_BYTES)
        if file_status != 'ok' or raw is None:
            raise LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID)
        if len(raw) != item['size']:
            raise LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID)
        if hashlib.sha256(raw).hexdigest() != item['sha256']:
            raise LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID)
        restored_payloads.append((name, raw))

    pre_restore_backup = lb.create_backup_set(env, home_str)

    set_registry_raw = next(
        (raw for name, raw in restored_payloads if name == li.REGISTRY_FILE),
        None,
    )
    kept_registry = _keeps_present_registry(
        home_str, config_dir, set_registry_raw
    )

    try:
        for name, raw in restored_payloads:
            if name == li.REGISTRY_FILE and kept_registry:
                continue
            target_path = posix_join(config_dir, name)
            if os.path.lexists(target_path):
                info = os.lstat(target_path)
                if (
                    stat.S_ISLNK(info.st_mode)
                    or not stat.S_ISREG(info.st_mode)
                    or not lb._is_owned_by_current_user(info)
                ):
                    raise LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID)
            _atomic_replace_0600(config_dir, target_path, raw)
        lb._fsync_dir(config_dir)
    except LifecycleRestoreError:
        raise
    except OSError as exc:
        raise LifecycleRestoreError(CODE_RESTORE_SOURCE_INVALID) from exc

    return pre_restore_backup, kept_registry
