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


def _check_dir_stat(
    st: os.stat_result,
    path: Path,
    *,
    check_owner_and_mode: bool,
    is_base: bool = False,
) -> None:
    if stat.S_ISLNK(st.st_mode):
        raise RegistryIOError(
            "REGISTRY_BASE_SYMLINK" if is_base else "REGISTRY_DIR_SYMLINK",
            f"symbolic link is not allowed: {path}",
        )
    if not stat.S_ISDIR(st.st_mode):
        raise RegistryIOError(
            "REGISTRY_BASE_NOT_DIRECTORY" if is_base else "REGISTRY_DIR_NOT_DIRECTORY",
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


def _open_dir_nofollow(path: Path, *, dir_fd: int | None = None, is_base: bool = False) -> int:
    flags = os.O_RDONLY | os.O_NOFOLLOW
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    target: str | Path = path.name if dir_fd is not None else path
    try:
        return os.open(target, flags, dir_fd=dir_fd)
    except FileNotFoundError as exc:
        raise RegistryIOError(
            "REGISTRY_BASE_NOT_FOUND" if is_base else "REGISTRY_DIR_NOT_FOUND",
            f"directory does not exist: {path}",
        ) from exc
    except OSError as exc:
        if exc.errno in (errno.ELOOP, getattr(errno, "EMLINK", -1)):
            raise RegistryIOError(
                "REGISTRY_BASE_SYMLINK" if is_base else "REGISTRY_DIR_SYMLINK",
                f"symbolic link is not allowed: {path}",
            ) from exc
        if exc.errno == errno.ENOTDIR:
            raise RegistryIOError(
                "REGISTRY_BASE_NOT_DIRECTORY" if is_base else "REGISTRY_DIR_NOT_DIRECTORY",
                f"not a directory: {path}",
            ) from exc
        raise


def _open_validated_dir_fd(
    path: Path,
    *,
    check_owner_and_mode: bool = True,
    is_base: bool = False,
    dir_fd: int | None = None,
) -> int:
    target: str | Path = path.name if dir_fd is not None else path
    try:
        st = os.stat(target, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError as exc:
        raise RegistryIOError(
            "REGISTRY_BASE_NOT_FOUND" if is_base else "REGISTRY_DIR_NOT_FOUND",
            f"directory does not exist: {path}",
        ) from exc
    _check_dir_stat(st, path, check_owner_and_mode=check_owner_and_mode, is_base=is_base)

    fd = _open_dir_nofollow(path, dir_fd=dir_fd, is_base=is_base)
    try:
        _check_dir_stat(os.fstat(fd), path, check_owner_and_mode=check_owner_and_mode, is_base=is_base)
    except Exception:
        os.close(fd)
        raise
    return fd


def _to_raw_abs_path(path: str | os.PathLike[str]) -> Path:
    """Convert ``path`` to an absolute Path without collapsing ``..`` components."""
    raw = os.fspath(path)
    if os.path.isabs(raw):
        return Path(raw)
    return Path(os.getcwd()) / raw


def _close_stack(stack: list[tuple[int, Path]], *, keep_top: bool = False) -> None:
    end = len(stack) - 1 if keep_top else len(stack)
    for fd, _ in reversed(stack[:end]):
        os.close(fd)


def _open_validated_raw_path_fd(
    raw_abs: Path,
    *,
    is_base: bool = False,
) -> tuple[int, Path]:
    """Walk ``raw_abs`` from its anchor without following symlinks and return ``(fd, resolved_path)``."""
    parts = raw_abs.parts
    anchor = Path(parts[0])
    stack: list[tuple[int, Path]] = [
        (_open_validated_dir_fd(anchor, check_owner_and_mode=False, is_base=is_base), anchor)
    ]
    try:
        for part in parts[1:]:
            if part == ".":
                continue
            if part == "..":
                if len(stack) > 1:
                    fd, _ = stack.pop()
                    os.close(fd)
                continue
            cur_fd, cur_path = stack[-1]
            next_path = cur_path / part
            next_fd = _open_validated_dir_fd(
                next_path,
                check_owner_and_mode=False,
                is_base=is_base,
                dir_fd=cur_fd,
            )
            stack.append((next_fd, next_path))
        top_fd, top_path = stack[-1]
        _close_stack(stack, keep_top=True)
        return top_fd, top_path
    except Exception:
        _close_stack(stack)
        raise


def _open_or_prepare_registry_dir_fd(
    registry_dir: str | os.PathLike[str],
    *,
    base_dir: str | os.PathLike[str] | None = None,
    create_final: bool = False,
) -> tuple[int, Path]:
    """Validate (and optionally create) ``registry_dir`` without collapsing ``..`` before checks."""
    dir_raw_abs = _to_raw_abs_path(registry_dir)

    if base_dir is not None:
        base_raw_abs = _to_raw_abs_path(base_dir)
        base_fd, base_abs = _open_validated_raw_path_fd(base_raw_abs, is_base=True)
        stack: list[tuple[int, Path]] = [(base_fd, base_abs)]
        try:
            base_parts = base_abs.parts
            dir_parts = dir_raw_abs.parts
            if dir_parts[: len(base_parts)] != base_parts:
                raise RegistryIOError(
                    "REGISTRY_PATH_OUTSIDE_BASE",
                    f"registry path {dir_raw_abs} is outside base {base_abs}",
                )

            for part in dir_parts[len(base_parts) :]:
                if part == ".":
                    continue
                if part == "..":
                    if len(stack) <= 1:
                        raise RegistryIOError(
                            "REGISTRY_PATH_OUTSIDE_BASE",
                            f"registry path {dir_raw_abs} is outside base {base_abs}",
                        )
                    fd, _ = stack.pop()
                    os.close(fd)
                    continue
                cur_fd, cur_path = stack[-1]
                next_path = cur_path / part
                if create_final:
                    next_fd = _ensure_dir_fd(next_path, dir_fd=cur_fd)
                else:
                    next_fd = _open_validated_dir_fd(
                        next_path,
                        check_owner_and_mode=True,
                        dir_fd=cur_fd,
                    )
                stack.append((next_fd, next_path))

            top_fd, top_path = stack[-1]
            _check_dir_stat(os.fstat(top_fd), top_path, check_owner_and_mode=True)
            _close_stack(stack, keep_top=True)
            return top_fd, top_path
        except Exception:
            _close_stack(stack)
            raise

    parts = dir_raw_abs.parts
    anchor = Path(parts[0])
    stack = [(_open_validated_dir_fd(anchor, check_owner_and_mode=False), anchor)]
    try:
        last_idx = len(parts) - 1
        for idx in range(1, len(parts)):
            part = parts[idx]
            if part == ".":
                continue
            if part == "..":
                if len(stack) > 1:
                    fd, _ = stack.pop()
                    os.close(fd)
                continue
            cur_fd, cur_path = stack[-1]
            next_path = cur_path / part
            is_last = idx == last_idx
            if is_last and create_final:
                next_fd = _ensure_dir_fd(next_path, dir_fd=cur_fd)
            else:
                next_fd = _open_validated_dir_fd(
                    next_path,
                    check_owner_and_mode=is_last,
                    dir_fd=cur_fd,
                )
            stack.append((next_fd, next_path))

        top_fd, top_path = stack[-1]
        _check_dir_stat(os.fstat(top_fd), top_path, check_owner_and_mode=True)
        _close_stack(stack, keep_top=True)
        return top_fd, top_path
    except Exception:
        _close_stack(stack)
        raise


def _ensure_dir_fd(path: Path, *, dir_fd: int | None = None) -> int:
    target: str | Path = path.name if dir_fd is not None else path
    created = False
    try:
        st = os.stat(target, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        try:
            os.mkdir(target, 0o700, dir_fd=dir_fd)
            created = True
        except FileExistsError:
            created = False
        except FileNotFoundError as exc:
            raise RegistryIOError("REGISTRY_BASE_NOT_FOUND", f"parent directory does not exist: {path.parent}") from exc
    else:
        _check_dir_stat(st, path, check_owner_and_mode=True)

    child_fd = _open_dir_nofollow(path, dir_fd=dir_fd)
    try:
        if created:
            os.fchmod(child_fd, 0o700)
        _check_dir_stat(os.fstat(child_fd), path, check_owner_and_mode=True)
    except Exception:
        os.close(child_fd)
        raise
    return child_fd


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
    dir_fd, target_abs = _open_or_prepare_registry_dir_fd(
        registry_dir,
        base_dir=base_dir,
        create_final=True,
    )
    os.close(dir_fd)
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
    *,
    base_dir: str | os.PathLike[str] | None = None,
) -> Path:
    """Atomically write ``record`` as JSON with mode 0600 into ``registry_dir``."""
    safe_name = _validate_filename(name)
    dir_fd, dir_path = _open_or_prepare_registry_dir_fd(
        registry_dir,
        base_dir=base_dir,
        create_final=False,
    )
    target_path = dir_path / safe_name
    try:
        if not isinstance(record, dict):
            raise RegistryIOError("REGISTRY_RECORD_NOT_OBJECT", "record must be a JSON object")

        try:
            payload = (json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise RegistryIOError("REGISTRY_RECORD_NOT_SERIALIZABLE", f"record is not valid JSON: {exc}") from exc

        tmp_name: str | None = None
        fd = -1
        for _ in range(16):
            candidate = f".tmp.{os.getpid()}.{secrets.token_hex(8)}"
            try:
                fd = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=dir_fd,
                )
                tmp_name = candidate
                break
            except FileExistsError:
                continue

        if tmp_name is None or fd < 0:
            raise RegistryIOError("REGISTRY_TEMP_FILE_COLLISION", "could not allocate unique temporary file")

        try:
            with os.fdopen(fd, "wb") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.replace(tmp_name, safe_name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            except IsADirectoryError as exc:
                raise RegistryIOError(
                    "REGISTRY_RECORD_NOT_REGULAR_FILE",
                    f"record target is a directory: {target_path}",
                ) from exc
            except OSError as exc:
                if exc.errno == errno.EISDIR:
                    raise RegistryIOError(
                        "REGISTRY_RECORD_NOT_REGULAR_FILE",
                        f"record target is a directory: {target_path}",
                    ) from exc
                raise
            tmp_name = None
            os.fsync(dir_fd)
        finally:
            if tmp_name is not None:
                try:
                    os.unlink(tmp_name, dir_fd=dir_fd)
                except FileNotFoundError:
                    pass
    finally:
        os.close(dir_fd)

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


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-standard JSON constant is not allowed: {value}")


def read_record(
    registry_dir: str | os.PathLike[str],
    name: str,
    *,
    expected_schema_version: Any,
    allowed_fields: Iterable[str],
    base_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Read and validate one JSON object record without following symbolic links."""
    safe_name = _validate_filename(name)
    dir_fd, dir_path = _open_or_prepare_registry_dir_fd(
        registry_dir,
        base_dir=base_dir,
        create_final=False,
    )
    target_path = dir_path / safe_name
    try:
        try:
            pre_st = os.stat(safe_name, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError as exc:
            raise RegistryIOError("REGISTRY_RECORD_NOT_FOUND", f"record does not exist: {target_path}") from exc
        _check_record_stat(pre_st, target_path)

        try:
            fd = os.open(safe_name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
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
    finally:
        os.close(dir_fd)

    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise RegistryIOError("REGISTRY_RECORD_INVALID_JSON", f"record is not valid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise RegistryIOError("REGISTRY_RECORD_NOT_OBJECT", "record must be a JSON object")

    if "schema_version" not in data:
        raise RegistryIOError("REGISTRY_RECORD_MISSING_SCHEMA_VERSION", "record is missing schema_version")

    actual_version = data["schema_version"]
    if (
        type(actual_version) is not type(expected_schema_version)
        or actual_version != expected_schema_version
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
