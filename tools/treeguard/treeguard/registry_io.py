"""Owner-only atomic JSON record storage for the TreeGuard registry."""

from __future__ import annotations

import errno
import json
import os
import secrets
import stat
from collections.abc import Iterable
from pathlib import Path
from typing import Any


class RegistryIOError(Exception):
    """Refusal raised by registry storage operations with a stable reason code."""

    def __init__(self, reason: str, message: str = "") -> None:
        self.reason = reason
        self.message = message or reason
        super().__init__(f"{reason}: {message}" if message else reason)


def _check_dir_stat(st: os.stat_result, path: Path, *, check_owner_and_mode: bool) -> None:
    if stat.S_ISLNK(st.st_mode):
        raise RegistryIOError(
            "REGISTRY_DIR_SYMLINK" if check_owner_and_mode else "REGISTRY_BASE_SYMLINK",
            f"symbolic link is not allowed: {path}",
        )
    if not stat.S_ISDIR(st.st_mode):
        raise RegistryIOError(
            "REGISTRY_DIR_NOT_DIRECTORY" if check_owner_and_mode else "REGISTRY_BASE_NOT_DIRECTORY",
            f"not a directory: {path}",
        )
    if check_owner_and_mode:
        if st.st_uid != os.geteuid():
            raise RegistryIOError(
                "REGISTRY_DIR_UNTRUSTED_OWNER",
                f"directory not owned by current user: {path}",
            )
        if stat.S_IMODE(st.st_mode) & 0o077 != 0:
            raise RegistryIOError(
                "REGISTRY_DIR_INSECURE_PERMISSIONS",
                f"directory grants permissions to group or others: {path}",
            )


def _open_dir_nofollow(path: Path) -> int:
    flags = os.O_RDONLY | os.O_NOFOLLOW
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    try:
        return os.open(path, flags)
    except FileNotFoundError as exc:
        raise RegistryIOError("REGISTRY_DIR_NOT_FOUND", f"directory does not exist: {path}") from exc
    except OSError as exc:
        if exc.errno in (errno.ELOOP, getattr(errno, "EMLINK", -1)):
            raise RegistryIOError("REGISTRY_DIR_SYMLINK", f"symbolic link is not allowed: {path}") from exc
        if exc.errno == errno.ENOTDIR:
            raise RegistryIOError("REGISTRY_DIR_NOT_DIRECTORY", f"not a directory: {path}") from exc
        raise


def _validate_existing_dir(path: Path) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError as exc:
        raise RegistryIOError("REGISTRY_DIR_NOT_FOUND", f"directory does not exist: {path}") from exc
    _check_dir_stat(st, path, check_owner_and_mode=True)

    fd = _open_dir_nofollow(path)
    try:
        _check_dir_stat(os.fstat(fd), path, check_owner_and_mode=True)
    finally:
        os.close(fd)


def _ensure_single_dir(path: Path) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            st = os.lstat(path)
            _check_dir_stat(st, path, check_owner_and_mode=True)
            return
        except FileNotFoundError as exc:
            raise RegistryIOError("REGISTRY_BASE_NOT_FOUND", f"parent directory does not exist: {path.parent}") from exc
        fd = _open_dir_nofollow(path)
        try:
            os.fchmod(fd, 0o700)
            _check_dir_stat(os.fstat(fd), path, check_owner_and_mode=True)
        finally:
            os.close(fd)
        return

    _check_dir_stat(st, path, check_owner_and_mode=True)


def prepare_registry_dir(
    registry_dir: str | os.PathLike[str],
    *,
    base_dir: str | os.PathLike[str] | None = None,
) -> Path:
    """Ensure ``registry_dir`` exists with mode 0700 and safe ownership/ancestry.

    When ``base_dir`` is provided, every existing or created component from
    ``base_dir`` down to ``registry_dir`` must be inside ``base_dir``, must not
    be a symbolic link, must be a directory owned by the current user, and must
    grant no permissions to group or others.
    """
    target_abs = Path(os.path.abspath(os.fspath(registry_dir)))

    if base_dir is not None:
        base_abs = Path(os.path.abspath(os.fspath(base_dir)))
        try:
            rel = target_abs.relative_to(base_abs)
        except ValueError as exc:
            raise RegistryIOError(
                "REGISTRY_PATH_OUTSIDE_BASE",
                f"registry path {target_abs} is outside base {base_abs}",
            ) from exc

        try:
            base_st = os.lstat(base_abs)
        except FileNotFoundError as exc:
            raise RegistryIOError("REGISTRY_BASE_NOT_FOUND", f"base directory does not exist: {base_abs}") from exc
        _check_dir_stat(base_st, base_abs, check_owner_and_mode=False)

        if not rel.parts:
            _validate_existing_dir(target_abs)
            return target_abs

        cur = base_abs
        for part in rel.parts:
            cur = cur / part
            _ensure_single_dir(cur)
    else:
        _ensure_single_dir(target_abs)

    _validate_existing_dir(target_abs)
    return target_abs


def _validate_filename(name: str) -> str:
    if not isinstance(name, str) or not name:
        raise RegistryIOError("REGISTRY_INVALID_FILENAME", "file name must be a non-empty string")
    if "\x00" in name:
        raise RegistryIOError("REGISTRY_INVALID_FILENAME", "file name must not contain NUL bytes")
    if "/" in name or "\\" in name or os.sep in name or (os.altsep and os.altsep in name):
        raise RegistryIOError("REGISTRY_INVALID_FILENAME", f"file name must not contain path separators: {name!r}")
    if name.startswith("."):
        raise RegistryIOError("REGISTRY_INVALID_FILENAME", f"file name must not start with a dot: {name!r}")
    return name


def write_record(
    registry_dir: str | os.PathLike[str],
    name: str,
    record: dict[str, Any],
) -> Path:
    """Atomically write ``record`` as JSON with mode 0600 into ``registry_dir``."""
    safe_name = _validate_filename(name)
    dir_path = Path(os.path.abspath(os.fspath(registry_dir)))
    _validate_existing_dir(dir_path)

    if not isinstance(record, dict):
        raise RegistryIOError("REGISTRY_RECORD_NOT_OBJECT", "record must be a JSON object")

    try:
        payload = (json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise RegistryIOError("REGISTRY_RECORD_NOT_SERIALIZABLE", f"record is not valid JSON: {exc}") from exc

    target_path = dir_path / safe_name
    tmp_path: Path | None = None
    fd = -1
    for _ in range(16):
        candidate = dir_path / f".tmp.{os.getpid()}.{secrets.token_hex(8)}"
        try:
            fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            tmp_path = candidate
            break
        except FileExistsError:
            continue

    if tmp_path is None or fd < 0:
        raise RegistryIOError("REGISTRY_TEMP_FILE_COLLISION", "could not allocate unique temporary file")

    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
        tmp_path = None

        dir_fd = _open_dir_nofollow(dir_path)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except FileNotFoundError:
                pass

    return target_path


def _check_record_stat(st: os.stat_result, path: Path) -> None:
    if stat.S_ISLNK(st.st_mode):
        raise RegistryIOError("REGISTRY_RECORD_SYMLINK", f"record target is a symbolic link: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise RegistryIOError("REGISTRY_RECORD_NOT_REGULAR_FILE", f"record target is not a regular file: {path}")
    if st.st_uid != os.geteuid():
        raise RegistryIOError("REGISTRY_RECORD_UNTRUSTED_OWNER", f"record not owned by current user: {path}")
    if stat.S_IMODE(st.st_mode) & 0o077 != 0:
        raise RegistryIOError(
            "REGISTRY_RECORD_INSECURE_PERMISSIONS",
            f"record grants permissions to group or others: {path}",
        )


def read_record(
    registry_dir: str | os.PathLike[str],
    name: str,
    *,
    expected_schema_version: Any,
    allowed_fields: Iterable[str],
) -> dict[str, Any]:
    """Read and validate one JSON object record without following symbolic links."""
    safe_name = _validate_filename(name)
    dir_path = Path(os.path.abspath(os.fspath(registry_dir)))
    _validate_existing_dir(dir_path)

    target_path = dir_path / safe_name
    try:
        pre_st = os.lstat(target_path)
    except FileNotFoundError as exc:
        raise RegistryIOError("REGISTRY_RECORD_NOT_FOUND", f"record does not exist: {target_path}") from exc
    _check_record_stat(pre_st, target_path)

    try:
        fd = os.open(target_path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError as exc:
        raise RegistryIOError("REGISTRY_RECORD_NOT_FOUND", f"record does not exist: {target_path}") from exc
    except OSError as exc:
        if exc.errno in (errno.ELOOP, getattr(errno, "EMLINK", -1)):
            raise RegistryIOError("REGISTRY_RECORD_SYMLINK", f"record target is a symbolic link: {target_path}") from exc
        raise

    try:
        _check_record_stat(os.fstat(fd), target_path)
    except Exception:
        os.close(fd)
        raise

    with os.fdopen(fd, "rb") as handle:
        raw = handle.read()

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RegistryIOError("REGISTRY_RECORD_INVALID_JSON", f"record is not valid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise RegistryIOError("REGISTRY_RECORD_NOT_OBJECT", "record must be a JSON object")

    if "schema_version" not in data:
        raise RegistryIOError("REGISTRY_RECORD_MISSING_SCHEMA_VERSION", "record is missing schema_version")

    actual_version = data["schema_version"]
    if (
        actual_version != expected_schema_version
        or isinstance(actual_version, bool) != isinstance(expected_schema_version, bool)
    ):
        raise RegistryIOError(
            "REGISTRY_RECORD_SCHEMA_VERSION_MISMATCH",
            f"expected schema_version {expected_schema_version!r}, got {actual_version!r}",
        )

    permitted = set(allowed_fields) | {"schema_version"}
    unknown = sorted(set(data.keys()) - permitted)
    if unknown:
        raise RegistryIOError(
            "REGISTRY_RECORD_UNKNOWN_FIELD",
            f"record contains unknown fields: {', '.join(unknown)}",
        )

    return data
