"""Read-only plan and confirmed apply for standard per-user data directories (issue #3094, A13.4).

Plans the standard per-user data directories resolved on ``main``:

* ``config``: ``config_override._resolve_user_config_dir`` (which delegates to
  ``user_config_paths.user_config_dir``)
* ``project_registry``: ``project_paths.registry_paths``
* ``task_store``: ``task_store.default_root`` (inside the per-user state directory)
* ``diagnostics``: ``diagnostics_settings.resolve_diagnostics_home``

Each directory is classified as ``present`` (existing, non-symlink directory
owned by the current user and neither group- nor world-writable), ``create``
(missing and to be created owner-only with mode ``0o700``), or ``refused`` with
a fixed code.  Planning writes nothing.

``apply_data_directories_plan`` rebuilds the plan, verifies the confirmed
digest, and creates only the directories planned as ``create`` using exclusive
owner-only ``os.mkdir(..., 0o700)``, refusing if anything changed since the
plan and never changing, moving, or deleting an existing directory or its
contents.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat

from . import config_override, diagnostics_settings, project_paths, task_store
from .config_override import ConfigOverrideError
from .errors import LLMToolError
from .user_config_paths import UserConfigDirError

COMMAND = 'data directories plan'
PLAN_FORMAT_VERSION = 1
OWNER_ONLY_MODE = 0o700

PRESENT = 'present'
CREATE = 'create'
REFUSED = 'refused'

DATA_DIR_SYMLINK = 'DATA_DIR_SYMLINK'
DATA_DIR_NOT_DIRECTORY = 'DATA_DIR_NOT_DIRECTORY'
DATA_DIR_NOT_OWNED = 'DATA_DIR_NOT_OWNED'
DATA_DIR_WRITABLE = 'DATA_DIR_WRITABLE'
DATA_DIR_UNAVAILABLE = 'DATA_DIR_UNAVAILABLE'
DATA_DIR_CHANGED = 'DATA_DIR_CHANGED'
DATA_DIR_DIGEST_MISMATCH = 'DATA_DIR_DIGEST_MISMATCH'
DATA_DIR_NOT_APPLIABLE = 'DATA_DIR_NOT_APPLIABLE'
DATA_DIR_CREATE_FAILED = 'DATA_DIR_CREATE_FAILED'


class DataDirsError(ValueError):
    """A data-directory plan or apply refusal carrying one fixed ``code``."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class DataDirEntry:
    """One standard per-user data directory and its planned status."""

    name: str
    path: Path
    status: str
    mode: int | None = None
    refusal: str | None = None


@dataclass(frozen=True)
class DataDirsPlan:
    """The planned status of each standard per-user data directory."""

    entries: tuple[DataDirEntry, ...]
    plan_digest: str

    @property
    def appliable(self):
        return not any(entry.status == REFUSED for entry in self.entries)

    @property
    def refusal(self):
        for entry in self.entries:
            if entry.status == REFUSED:
                return entry.refusal
        return None


def _normalize_home(home):
    try:
        home_str = os.fspath(home)
    except TypeError:
        raise DataDirsError(DATA_DIR_UNAVAILABLE) from None
    if type(home_str) is not str or not home_str:
        raise DataDirsError(DATA_DIR_UNAVAILABLE)
    if not PurePosixPath(home_str).is_absolute():
        raise DataDirsError(DATA_DIR_UNAVAILABLE)
    return home_str


def _resolve_task_store_dir(home_str):
    previous = os.environ.get('HOME')
    os.environ['HOME'] = home_str
    try:
        return Path(task_store.default_root())
    finally:
        if previous is None:
            os.environ.pop('HOME', None)
        else:
            os.environ['HOME'] = previous


def _resolve_standard_directories(home_str, environ):
    try:
        config_dir = config_override._resolve_user_config_dir(environ, home_str)
        registry_dir = Path(project_paths.registry_paths(home_str, 'default')[1].parent)
        task_store_dir = _resolve_task_store_dir(home_str)
        diagnostics_dir = diagnostics_settings.resolve_diagnostics_home(
            environ=environ, home=home_str)
    except (ConfigOverrideError, UserConfigDirError, LLMToolError,
            ValueError, TypeError):
        raise DataDirsError(DATA_DIR_UNAVAILABLE) from None
    return (
        ('config', config_dir),
        ('project_registry', registry_dir),
        ('task_store', task_store_dir),
        ('diagnostics', diagnostics_dir),
    )


def _check_stat(info, uid):
    if stat.S_ISLNK(info.st_mode):
        return DATA_DIR_SYMLINK
    if not stat.S_ISDIR(info.st_mode):
        return DATA_DIR_NOT_DIRECTORY
    if info.st_uid != uid:
        return DATA_DIR_NOT_OWNED
    if stat.S_IMODE(info.st_mode) & 0o022:
        return DATA_DIR_WRITABLE
    return None


def _inspect_directory(path, home_path, uid):
    try:
        relative = path.relative_to(home_path)
    except ValueError:
        relative = None
    if relative is not None and relative.parts:
        current = home_path
        for part in relative.parts[:-1]:
            current = current / part
            try:
                info = os.lstat(current)
            except FileNotFoundError:
                break
            except OSError:
                return REFUSED, None, DATA_DIR_UNAVAILABLE
            refusal = _check_stat(info, uid)
            if refusal is not None:
                return REFUSED, None, refusal

    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return CREATE, OWNER_ONLY_MODE, None
    except OSError:
        return REFUSED, None, DATA_DIR_UNAVAILABLE

    refusal = _check_stat(info, uid)
    if refusal is not None:
        return REFUSED, None, refusal
    return PRESENT, None, None


def _compute_digest(entries):
    payload = {
        'command': COMMAND,
        'version': PLAN_FORMAT_VERSION,
        'entries': [
            {
                'name': entry.name,
                'path_sha256': hashlib.sha256(
                    os.fspath(entry.path).encode('utf-8')).hexdigest(),
                'status': entry.status,
                'mode': entry.mode,
                'refusal': entry.refusal,
            }
            for entry in entries
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True,
                         separators=(',', ':')).encode('ascii')
    return hashlib.sha256(encoded).hexdigest()


def plan_data_directories(*, home, environ):
    """Return a read-only :class:`DataDirsPlan` for the standard directories."""
    if not isinstance(environ, Mapping):
        raise DataDirsError(DATA_DIR_UNAVAILABLE)
    home_str = _normalize_home(home)
    home_path = Path(home_str)
    resolved = _resolve_standard_directories(home_str, environ)
    uid = os.getuid()
    entries = []
    for name, path in resolved:
        status, mode, refusal = _inspect_directory(path, home_path, uid)
        entries.append(DataDirEntry(
            name=name, path=path, status=status, mode=mode, refusal=refusal))
    entry_tuple = tuple(entries)
    return DataDirsPlan(entries=entry_tuple,
                        plan_digest=_compute_digest(entry_tuple))


def _missing_ancestors(path):
    missing = []
    current = path
    while True:
        try:
            os.lstat(current)
            return missing
        except FileNotFoundError:
            missing.append(current)
            parent = current.parent
            if parent == current:
                raise DataDirsError(DATA_DIR_CREATE_FAILED) from None
            current = parent
        except OSError:
            raise DataDirsError(DATA_DIR_CREATE_FAILED) from None


def _create_exclusive(path, uid, created_in_run):
    if path in created_in_run:
        try:
            info = os.lstat(path)
        except OSError:
            raise DataDirsError(DATA_DIR_CHANGED) from None
        if _check_stat(info, uid) is not None:
            raise DataDirsError(DATA_DIR_CHANGED)
        return

    for directory in reversed(_missing_ancestors(path)):
        try:
            os.mkdir(directory, OWNER_ONLY_MODE)
        except FileExistsError:
            raise DataDirsError(DATA_DIR_CHANGED) from None
        except OSError:
            raise DataDirsError(DATA_DIR_CREATE_FAILED) from None
        try:
            info = os.lstat(directory)
        except OSError:
            raise DataDirsError(DATA_DIR_CREATE_FAILED) from None
        if _check_stat(info, uid) is not None:
            raise DataDirsError(DATA_DIR_CHANGED)
        if stat.S_IMODE(info.st_mode) != OWNER_ONLY_MODE:
            try:
                os.chmod(directory, OWNER_ONLY_MODE)
            except OSError:
                raise DataDirsError(DATA_DIR_CREATE_FAILED) from None
        created_in_run.add(directory)


def apply_data_directories_plan(plan, plan_digest, *, home, environ):
    """Create only missing directories from a confirmed :class:`DataDirsPlan`."""
    if not isinstance(plan, DataDirsPlan) or not plan.appliable:
        raise DataDirsError(DATA_DIR_NOT_APPLIABLE)
    if type(plan_digest) is not str or plan_digest != plan.plan_digest:
        raise DataDirsError(DATA_DIR_DIGEST_MISMATCH)

    rebuilt = plan_data_directories(home=home, environ=environ)
    if not rebuilt.appliable:
        raise DataDirsError(rebuilt.refusal or DATA_DIR_NOT_APPLIABLE)
    if rebuilt.plan_digest != plan_digest:
        raise DataDirsError(DATA_DIR_CHANGED)

    uid = os.getuid()
    created_in_run = set()
    for entry in rebuilt.entries:
        if entry.status == PRESENT:
            try:
                info = os.lstat(entry.path)
            except OSError:
                raise DataDirsError(DATA_DIR_CHANGED) from None
            if _check_stat(info, uid) is not None:
                raise DataDirsError(DATA_DIR_CHANGED)
        elif entry.status == CREATE:
            _create_exclusive(entry.path, uid, created_in_run)
        else:
            raise DataDirsError(entry.refusal or DATA_DIR_NOT_APPLIABLE)
    return rebuilt


__all__ = [
    'COMMAND',
    'CREATE',
    'DATA_DIR_CHANGED',
    'DATA_DIR_CREATE_FAILED',
    'DATA_DIR_DIGEST_MISMATCH',
    'DATA_DIR_NOT_APPLIABLE',
    'DATA_DIR_NOT_DIRECTORY',
    'DATA_DIR_NOT_OWNED',
    'DATA_DIR_SYMLINK',
    'DATA_DIR_UNAVAILABLE',
    'DATA_DIR_WRITABLE',
    'DataDirEntry',
    'DataDirsError',
    'DataDirsPlan',
    'OWNER_ONLY_MODE',
    'PLAN_FORMAT_VERSION',
    'PRESENT',
    'REFUSED',
    'apply_data_directories_plan',
    'plan_data_directories',
]
