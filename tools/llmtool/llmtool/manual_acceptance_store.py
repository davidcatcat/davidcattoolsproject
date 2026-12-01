"""#2793 O6: per-project, per-head human manual acceptance store."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from typing import Mapping, NoReturn, Optional, Union

from llmtool.merge_gate_decision import HumanAcceptance
from llmtool.project_atomic_write import ProjectWriteError, write_project_file
from llmtool.project_key import ProjectKeyError, check_key
from llmtool.user_config_paths import UserConfigDirError, user_config_dir

ACCEPTANCES_DIRNAME = "acceptances"
MAX_RECORD_BYTES = 4096

MANUAL_ACCEPTANCE_PROJECT_INVALID = "MANUAL_ACCEPTANCE_PROJECT_INVALID"
MANUAL_ACCEPTANCE_HEAD_INVALID = "MANUAL_ACCEPTANCE_HEAD_INVALID"
MANUAL_ACCEPTANCE_RECORD_INVALID = "MANUAL_ACCEPTANCE_RECORD_INVALID"
MANUAL_ACCEPTANCE_NOT_ACCEPTED = "MANUAL_ACCEPTANCE_NOT_ACCEPTED"
MANUAL_ACCEPTANCE_UNAUTHORIZED = "MANUAL_ACCEPTANCE_UNAUTHORIZED"
MANUAL_ACCEPTANCE_HOME_INVALID = "MANUAL_ACCEPTANCE_HOME_INVALID"
MANUAL_ACCEPTANCE_CONFIG_DIR_INVALID = "MANUAL_ACCEPTANCE_CONFIG_DIR_INVALID"
MANUAL_ACCEPTANCE_DIRECTORY_UNSAFE = "MANUAL_ACCEPTANCE_DIRECTORY_UNSAFE"
MANUAL_ACCEPTANCE_FILE_UNSAFE = "MANUAL_ACCEPTANCE_FILE_UNSAFE"
MANUAL_ACCEPTANCE_SYMLINK = "MANUAL_ACCEPTANCE_SYMLINK"
MANUAL_ACCEPTANCE_OVERSIZED = "MANUAL_ACCEPTANCE_OVERSIZED"
MANUAL_ACCEPTANCE_MALFORMED = "MANUAL_ACCEPTANCE_MALFORMED"
MANUAL_ACCEPTANCE_MISMATCHED = "MANUAL_ACCEPTANCE_MISMATCHED"
MANUAL_ACCEPTANCE_WRITE_FAILED = "MANUAL_ACCEPTANCE_WRITE_FAILED"
MANUAL_ACCEPTANCE_REMOVE_FAILED = "MANUAL_ACCEPTANCE_REMOVE_FAILED"

_HEAD_RE = re.compile(r"\A[0-9a-f]{40}\Z")
_RECORD_FIELDS = frozenset({"project", "head", "accepted", "authorized"})


class ManualAcceptanceStoreError(ValueError):
    """Sanitized manual-acceptance store refusal; ``code`` is the only detail."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _validate_project(project: object) -> str:
    try:
        return check_key(project)
    except ProjectKeyError:
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_PROJECT_INVALID) from None


def _validate_head(head: object) -> str:
    if type(head) is not str or _HEAD_RE.fullmatch(head) is None:
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_HEAD_INVALID)
    return head


def _validate_record(record: object) -> HumanAcceptance:
    if type(record) is not HumanAcceptance:
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_RECORD_INVALID)
    if type(record.accepted) is not bool or not record.accepted:
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_NOT_ACCEPTED)
    if type(record.authorized) is not bool or not record.authorized:
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_UNAUTHORIZED)
    _validate_project(record.project)
    _validate_head(record.head)
    return record


def _resolve_config_dir(
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Path:
    effective_env = os.environ if env is None else env
    if home is None:
        raw_home = effective_env.get("HOME")
        if raw_home is None:
            try:
                raw_home = str(Path.home())
            except RuntimeError:
                raise ManualAcceptanceStoreError(
                    MANUAL_ACCEPTANCE_HOME_INVALID
                ) from None
        effective_home = raw_home
    else:
        effective_home = os.fspath(home)
    if (
        type(effective_home) is not str
        or not effective_home
        or not PurePosixPath(effective_home).is_absolute()
    ):
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_HOME_INVALID)
    try:
        resolved = user_config_dir(effective_env, effective_home)
    except UserConfigDirError:
        raise ManualAcceptanceStoreError(
            MANUAL_ACCEPTANCE_CONFIG_DIR_INVALID
        ) from None
    return Path(resolved)


def _dir_open_flags() -> int:
    return (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )


def _raise_directory_open_error(path: Path, exc: OSError) -> NoReturn:
    if exc.errno == errno.ELOOP:
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_SYMLINK) from None
    # On Linux, O_DIRECTORY | O_NOFOLLOW on a symlink fails with ENOTDIR
    # rather than ELOOP; inspect the entry without following links.
    if exc.errno == errno.ENOTDIR:
        try:
            if stat.S_ISLNK(os.lstat(path).st_mode):
                raise ManualAcceptanceStoreError(
                    MANUAL_ACCEPTANCE_SYMLINK
                ) from None
        except OSError:
            pass
    raise ManualAcceptanceStoreError(
        MANUAL_ACCEPTANCE_DIRECTORY_UNSAFE
    ) from None


def _check_existing_directory(path: Path, *, require_owner_only: bool) -> None:
    descriptor = None
    try:
        descriptor = os.open(path, _dir_open_flags())
        info = os.fstat(descriptor)
    except FileNotFoundError:
        raise
    except OSError as exc:
        _raise_directory_open_error(path, exc)
    finally:
        if descriptor is not None:
            os.close(descriptor)

    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_DIRECTORY_UNSAFE)
    if require_owner_only and (stat.S_IMODE(info.st_mode) & 0o077) != 0:
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_DIRECTORY_UNSAFE)


def _ensure_private_directory(path: Path, *, require_owner_only: bool) -> None:
    try:
        _check_existing_directory(path, require_owner_only=require_owner_only)
        return
    except FileNotFoundError:
        pass

    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        _check_existing_directory(path, require_owner_only=require_owner_only)
        return
    except OSError:
        raise ManualAcceptanceStoreError(
            MANUAL_ACCEPTANCE_DIRECTORY_UNSAFE
        ) from None

    descriptor = None
    try:
        os.chmod(path, 0o700)
        descriptor = os.open(path, _dir_open_flags())
        os.fchmod(descriptor, 0o700)
        info = os.fstat(descriptor)
    except OSError as exc:
        _raise_directory_open_error(path, exc)
    finally:
        if descriptor is not None:
            os.close(descriptor)

    if (
        not stat.S_ISDIR(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o700
        or info.st_uid != os.geteuid()
    ):
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_DIRECTORY_UNSAFE)


def _ensure_storage_tree(config_dir: Path, project: str) -> Path:
    parent = config_dir.parent
    if parent != config_dir and parent != Path("/"):
        _ensure_private_directory(parent, require_owner_only=False)
    _ensure_private_directory(config_dir, require_owner_only=True)
    acceptances_dir = config_dir / ACCEPTANCES_DIRNAME
    _ensure_private_directory(acceptances_dir, require_owner_only=True)
    project_dir = acceptances_dir / project
    _ensure_private_directory(project_dir, require_owner_only=True)
    return project_dir


def _check_existing_storage_tree(config_dir: Path, project: str) -> Optional[Path]:
    acceptances_dir = config_dir / ACCEPTANCES_DIRNAME
    project_dir = acceptances_dir / project
    for directory in (config_dir, acceptances_dir, project_dir):
        try:
            _check_existing_directory(directory, require_owner_only=True)
        except FileNotFoundError:
            return None
    return project_dir


def acceptance_path(
    project: str,
    head: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Path:
    """Return the path for the stored manual acceptance record (no I/O)."""
    validated_project = _validate_project(project)
    validated_head = _validate_head(head)
    config_dir = _resolve_config_dir(env=env, home=home)
    return config_dir / ACCEPTANCES_DIRNAME / validated_project / f"{validated_head}.json"


def save_manual_acceptance(
    record: HumanAcceptance,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Path:
    """Atomically store an accepted and authorized ``HumanAcceptance`` record."""
    validated = _validate_record(record)
    config_dir = _resolve_config_dir(env=env, home=home)
    project_dir = _ensure_storage_tree(config_dir, validated.project)
    target = project_dir / f"{validated.head}.json"

    try:
        target_stat = os.lstat(target)
    except FileNotFoundError:
        target_stat = None
    except OSError:
        raise ManualAcceptanceStoreError(
            MANUAL_ACCEPTANCE_WRITE_FAILED
        ) from None
    if target_stat is not None:
        if stat.S_ISLNK(target_stat.st_mode):
            raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_SYMLINK)
        if not stat.S_ISREG(target_stat.st_mode):
            raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_WRITE_FAILED)

    payload = {
        "project": validated.project,
        "head": validated.head,
        "accepted": True,
        "authorized": True,
    }
    raw = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
    try:
        return write_project_file(target, raw)
    except ProjectWriteError:
        raise ManualAcceptanceStoreError(
            MANUAL_ACCEPTANCE_WRITE_FAILED
        ) from None


def load_manual_acceptance(
    project: str,
    head: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Optional[HumanAcceptance]:
    """Load the stored ``HumanAcceptance`` record, or ``None`` if absent."""
    validated_project = _validate_project(project)
    validated_head = _validate_head(head)
    config_dir = _resolve_config_dir(env=env, home=home)
    project_dir = _check_existing_storage_tree(config_dir, validated_project)
    if project_dir is None:
        return None
    target = project_dir / f"{validated_head}.json"

    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    descriptor = None
    try:
        descriptor = os.open(target, flags)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_MALFORMED)
        if info.st_uid != os.geteuid() or (stat.S_IMODE(info.st_mode) & 0o077) != 0:
            raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_FILE_UNSAFE)
        if info.st_size > MAX_RECORD_BYTES:
            raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_OVERSIZED)
        with os.fdopen(descriptor, "rb", closefd=True) as stream:
            descriptor = None
            raw = stream.read(MAX_RECORD_BYTES + 1)
    except FileNotFoundError:
        return None
    except ManualAcceptanceStoreError:
        raise
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_SYMLINK) from None
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_MALFORMED) from None
    finally:
        if descriptor is not None:
            os.close(descriptor)

    if len(raw) > MAX_RECORD_BYTES:
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_OVERSIZED)

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_MALFORMED) from None

    if type(data) is not dict or set(data) != _RECORD_FIELDS:
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_MALFORMED)
    if (
        type(data["project"]) is not str
        or type(data["head"]) is not str
        or type(data["accepted"]) is not bool
        or type(data["authorized"]) is not bool
    ):
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_MALFORMED)
    if data["project"] != validated_project or data["head"] != validated_head:
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_MISMATCHED)
    if not data["accepted"] or not data["authorized"]:
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_MALFORMED)

    return HumanAcceptance(
        accepted=True,
        project=data["project"],
        head=data["head"],
        authorized=True,
    )


def remove_manual_acceptance(
    project: str,
    head: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> None:
    """Delete the stored manual acceptance record; no-op when absent."""
    validated_project = _validate_project(project)
    validated_head = _validate_head(head)
    config_dir = _resolve_config_dir(env=env, home=home)
    project_dir = _check_existing_storage_tree(config_dir, validated_project)
    if project_dir is None:
        return None
    target = project_dir / f"{validated_head}.json"

    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return None
    except OSError:
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_MALFORMED) from None

    if stat.S_ISLNK(info.st_mode):
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_SYMLINK)
    if not stat.S_ISREG(info.st_mode):
        raise ManualAcceptanceStoreError(MANUAL_ACCEPTANCE_MALFORMED)

    try:
        os.unlink(target)
    except FileNotFoundError:
        return None
    except OSError:
        raise ManualAcceptanceStoreError(
            MANUAL_ACCEPTANCE_REMOVE_FAILED
        ) from None
    return None


__all__ = [
    "ACCEPTANCES_DIRNAME",
    "MANUAL_ACCEPTANCE_CONFIG_DIR_INVALID",
    "MANUAL_ACCEPTANCE_DIRECTORY_UNSAFE",
    "MANUAL_ACCEPTANCE_FILE_UNSAFE",
    "MANUAL_ACCEPTANCE_HEAD_INVALID",
    "MANUAL_ACCEPTANCE_HOME_INVALID",
    "MANUAL_ACCEPTANCE_MALFORMED",
    "MANUAL_ACCEPTANCE_MISMATCHED",
    "MANUAL_ACCEPTANCE_NOT_ACCEPTED",
    "MANUAL_ACCEPTANCE_OVERSIZED",
    "MANUAL_ACCEPTANCE_PROJECT_INVALID",
    "MANUAL_ACCEPTANCE_RECORD_INVALID",
    "MANUAL_ACCEPTANCE_REMOVE_FAILED",
    "MANUAL_ACCEPTANCE_SYMLINK",
    "MANUAL_ACCEPTANCE_UNAUTHORIZED",
    "MANUAL_ACCEPTANCE_WRITE_FAILED",
    "MAX_RECORD_BYTES",
    "ManualAcceptanceStoreError",
    "acceptance_path",
    "load_manual_acceptance",
    "remove_manual_acceptance",
    "save_manual_acceptance",
]
