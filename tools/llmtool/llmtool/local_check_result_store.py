"""#3560 A13.2: per-project, per-head, per-check local check result store."""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import stat
from typing import Mapping, NoReturn, Optional, Union

from llmtool.local_check_runner import (
    LOCAL_EXECUTION_MODE,
    STATUS_EXITED,
    STATUS_TIMEOUT,
    LocalCheckResult,
    StreamDigest,
)
from llmtool.merge_gate_decision import is_full_commit_head
from llmtool.project_atomic_write import ProjectWriteError, write_project_file
from llmtool.project_key import ProjectKeyError, check_key
from llmtool.user_config_paths import UserConfigDirError, user_config_dir

LOCAL_CHECK_RESULTS_DIRNAME = "local-check-results"
MAX_RECORD_BYTES = 4096

LOCAL_CHECK_RESULT_PROJECT_INVALID = "LOCAL_CHECK_RESULT_PROJECT_INVALID"
LOCAL_CHECK_RESULT_HEAD_INVALID = "LOCAL_CHECK_RESULT_HEAD_INVALID"
LOCAL_CHECK_RESULT_NAME_INVALID = "LOCAL_CHECK_RESULT_NAME_INVALID"
LOCAL_CHECK_RESULT_RECORD_INVALID = "LOCAL_CHECK_RESULT_RECORD_INVALID"
LOCAL_CHECK_RESULT_HOME_INVALID = "LOCAL_CHECK_RESULT_HOME_INVALID"
LOCAL_CHECK_RESULT_CONFIG_DIR_INVALID = "LOCAL_CHECK_RESULT_CONFIG_DIR_INVALID"
LOCAL_CHECK_RESULT_DIRECTORY_UNSAFE = "LOCAL_CHECK_RESULT_DIRECTORY_UNSAFE"
LOCAL_CHECK_RESULT_FILE_UNSAFE = "LOCAL_CHECK_RESULT_FILE_UNSAFE"
LOCAL_CHECK_RESULT_SYMLINK = "LOCAL_CHECK_RESULT_SYMLINK"
LOCAL_CHECK_RESULT_OVERSIZED = "LOCAL_CHECK_RESULT_OVERSIZED"
LOCAL_CHECK_RESULT_MALFORMED = "LOCAL_CHECK_RESULT_MALFORMED"
LOCAL_CHECK_RESULT_MISMATCHED = "LOCAL_CHECK_RESULT_MISMATCHED"
LOCAL_CHECK_RESULT_WRITE_FAILED = "LOCAL_CHECK_RESULT_WRITE_FAILED"

_RECORD_FIELDS = frozenset({
    "project",
    "head",
    "check",
    "status",
    "exit_code",
    "duration_seconds",
    "stdout",
    "stderr",
    "execution_mode",
})
_DIGEST_FIELDS = frozenset({
    "sha256",
    "bytes_seen",
    "bytes_read",
    "bytes_truncated",
})
_STATUSES = frozenset((STATUS_EXITED, STATUS_TIMEOUT))
_HEX = frozenset("0123456789abcdef")


class LocalCheckResultStoreError(ValueError):
    """Sanitized local-check-result store refusal; ``code`` is the only detail."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _validate_project(project: object) -> str:
    try:
        return check_key(project)
    except ProjectKeyError:
        raise LocalCheckResultStoreError(
            LOCAL_CHECK_RESULT_PROJECT_INVALID
        ) from None


def _validate_head(head: object) -> str:
    if not is_full_commit_head(head):
        raise LocalCheckResultStoreError(LOCAL_CHECK_RESULT_HEAD_INVALID)
    return head


def _is_valid_check_name(value: object) -> bool:
    return (
        type(value) is str
        and bool(value)
        and not value.isspace()
        and not any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)
    )


def _validate_check_name(check_name: object) -> str:
    if not _is_valid_check_name(check_name):
        raise LocalCheckResultStoreError(LOCAL_CHECK_RESULT_NAME_INVALID)
    return check_name


def _record_filename(check_name: str) -> str:
    digest = hashlib.sha256(
        check_name.encode("utf-8", "surrogatepass")
    ).hexdigest()
    return f"{digest}.json"


def _validate_result_values(
    status: object,
    exit_code: object,
    duration_seconds: object,
    execution_mode: object,
    code: str,
) -> float:
    def fail() -> NoReturn:
        raise LocalCheckResultStoreError(code)

    if type(status) is not str or status not in _STATUSES:
        fail()
    if exit_code is not None and type(exit_code) is not int:
        fail()
    if type(duration_seconds) not in (int, float):
        fail()
    try:
        duration = float(duration_seconds)
    except (OverflowError, ValueError):
        fail()
    if not math.isfinite(duration) or duration < 0.0:
        fail()
    if type(execution_mode) is not str or execution_mode != LOCAL_EXECUTION_MODE:
        fail()
    return duration


def _validate_digest_values(
    sha256: object,
    bytes_seen: object,
    bytes_read: object,
    bytes_truncated: object,
    code: str,
) -> None:
    if (
        type(sha256) is not str
        or len(sha256) != 64
        or any(ch not in _HEX for ch in sha256)
        or type(bytes_seen) is not int
        or type(bytes_read) is not int
        or type(bytes_truncated) is not int
        or bytes_seen < 0
        or bytes_read < 0
        or bytes_truncated < 0
        or bytes_read > bytes_seen
        or bytes_truncated != bytes_seen - bytes_read
    ):
        raise LocalCheckResultStoreError(code)


def _validate_result(result: object) -> LocalCheckResult:
    if type(result) is not LocalCheckResult:
        raise LocalCheckResultStoreError(LOCAL_CHECK_RESULT_RECORD_INVALID)
    _validate_result_values(
        result.status,
        result.exit_code,
        result.duration_seconds,
        result.execution_mode,
        LOCAL_CHECK_RESULT_RECORD_INVALID,
    )
    for digest in (result.stdout, result.stderr):
        if type(digest) is not StreamDigest:
            raise LocalCheckResultStoreError(
                LOCAL_CHECK_RESULT_RECORD_INVALID
            )
        _validate_digest_values(
            digest.sha256,
            digest.bytes_seen,
            digest.bytes_read,
            digest.bytes_truncated,
            LOCAL_CHECK_RESULT_RECORD_INVALID,
        )
    return result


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
                raise LocalCheckResultStoreError(
                    LOCAL_CHECK_RESULT_HOME_INVALID
                ) from None
        effective_home = raw_home
    else:
        effective_home = os.fspath(home)
    if (
        type(effective_home) is not str
        or not effective_home
        or not PurePosixPath(effective_home).is_absolute()
    ):
        raise LocalCheckResultStoreError(LOCAL_CHECK_RESULT_HOME_INVALID)
    try:
        resolved = user_config_dir(effective_env, effective_home)
    except UserConfigDirError:
        raise LocalCheckResultStoreError(
            LOCAL_CHECK_RESULT_CONFIG_DIR_INVALID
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
        raise LocalCheckResultStoreError(LOCAL_CHECK_RESULT_SYMLINK) from None
    # On Linux, O_DIRECTORY | O_NOFOLLOW on a symlink fails with ENOTDIR
    # rather than ELOOP; inspect the entry without following links.
    if exc.errno == errno.ENOTDIR:
        try:
            if stat.S_ISLNK(os.lstat(path).st_mode):
                raise LocalCheckResultStoreError(
                    LOCAL_CHECK_RESULT_SYMLINK
                ) from None
        except OSError:
            pass
    raise LocalCheckResultStoreError(
        LOCAL_CHECK_RESULT_DIRECTORY_UNSAFE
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
        raise LocalCheckResultStoreError(
            LOCAL_CHECK_RESULT_DIRECTORY_UNSAFE
        )
    if require_owner_only and (stat.S_IMODE(info.st_mode) & 0o077) != 0:
        raise LocalCheckResultStoreError(
            LOCAL_CHECK_RESULT_DIRECTORY_UNSAFE
        )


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
        raise LocalCheckResultStoreError(
            LOCAL_CHECK_RESULT_DIRECTORY_UNSAFE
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
        raise LocalCheckResultStoreError(
            LOCAL_CHECK_RESULT_DIRECTORY_UNSAFE
        )


def _ensure_storage_tree(config_dir: Path, project: str, head: str) -> Path:
    parent = config_dir.parent
    if parent != config_dir and parent != Path("/"):
        _ensure_private_directory(parent, require_owner_only=False)
    _ensure_private_directory(config_dir, require_owner_only=True)
    results_dir = config_dir / LOCAL_CHECK_RESULTS_DIRNAME
    _ensure_private_directory(results_dir, require_owner_only=True)
    project_dir = results_dir / project
    _ensure_private_directory(project_dir, require_owner_only=True)
    head_dir = project_dir / head
    _ensure_private_directory(head_dir, require_owner_only=True)
    return head_dir


def _check_existing_storage_tree(
    config_dir: Path, project: str, head: str
) -> Optional[Path]:
    results_dir = config_dir / LOCAL_CHECK_RESULTS_DIRNAME
    project_dir = results_dir / project
    head_dir = project_dir / head
    for directory in (config_dir, results_dir, project_dir, head_dir):
        try:
            _check_existing_directory(directory, require_owner_only=True)
        except FileNotFoundError:
            return None
    return head_dir


def local_check_result_path(
    project: str,
    head: str,
    check_name: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Path:
    """Return the path for one stored result record (no I/O)."""
    validated_project = _validate_project(project)
    validated_head = _validate_head(head)
    validated_check = _validate_check_name(check_name)
    config_dir = _resolve_config_dir(env=env, home=home)
    return (
        config_dir
        / LOCAL_CHECK_RESULTS_DIRNAME
        / validated_project
        / validated_head
        / _record_filename(validated_check)
    )


result_path = local_check_result_path


def _serialize(
    project: str, head: str, check_name: str, result: LocalCheckResult
) -> bytes:
    payload = {
        "project": project,
        "head": head,
        "check": check_name,
        "status": result.status,
        "exit_code": result.exit_code,
        "duration_seconds": result.duration_seconds,
        "stdout": {
            "sha256": result.stdout.sha256,
            "bytes_seen": result.stdout.bytes_seen,
            "bytes_read": result.stdout.bytes_read,
            "bytes_truncated": result.stdout.bytes_truncated,
        },
        "stderr": {
            "sha256": result.stderr.sha256,
            "bytes_seen": result.stderr.bytes_seen,
            "bytes_read": result.stderr.bytes_read,
            "bytes_truncated": result.stderr.bytes_truncated,
        },
        "execution_mode": result.execution_mode,
    }
    return (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")


def save_local_check_result(
    project: str,
    head: str,
    check_name: str,
    result: LocalCheckResult,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Path:
    """Atomically store one local check result for project, head and check."""
    validated_project = _validate_project(project)
    validated_head = _validate_head(head)
    validated_check = _validate_check_name(check_name)
    validated_result = _validate_result(result)

    raw = _serialize(
        validated_project, validated_head, validated_check, validated_result
    )
    if len(raw) > MAX_RECORD_BYTES:
        raise LocalCheckResultStoreError(LOCAL_CHECK_RESULT_OVERSIZED)

    config_dir = _resolve_config_dir(env=env, home=home)
    head_dir = _ensure_storage_tree(
        config_dir, validated_project, validated_head
    )
    target = head_dir / _record_filename(validated_check)

    try:
        target_stat = os.lstat(target)
    except FileNotFoundError:
        target_stat = None
    except OSError:
        raise LocalCheckResultStoreError(
            LOCAL_CHECK_RESULT_WRITE_FAILED
        ) from None
    if target_stat is not None:
        if stat.S_ISLNK(target_stat.st_mode):
            raise LocalCheckResultStoreError(LOCAL_CHECK_RESULT_SYMLINK)
        if not stat.S_ISREG(target_stat.st_mode):
            raise LocalCheckResultStoreError(
                LOCAL_CHECK_RESULT_WRITE_FAILED
            )
        if target_stat.st_uid != os.geteuid() or (
            stat.S_IMODE(target_stat.st_mode) & 0o077
        ) != 0:
            raise LocalCheckResultStoreError(
                LOCAL_CHECK_RESULT_FILE_UNSAFE
            )

    try:
        return write_project_file(target, raw)
    except ProjectWriteError:
        raise LocalCheckResultStoreError(
            LOCAL_CHECK_RESULT_WRITE_FAILED
        ) from None


def _read_record_bytes(target: Path) -> Optional[bytes]:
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
            raise LocalCheckResultStoreError(
                LOCAL_CHECK_RESULT_MALFORMED
            )
        if info.st_uid != os.geteuid() or (
            stat.S_IMODE(info.st_mode) & 0o077
        ) != 0:
            raise LocalCheckResultStoreError(
                LOCAL_CHECK_RESULT_FILE_UNSAFE
            )
        if info.st_size > MAX_RECORD_BYTES:
            raise LocalCheckResultStoreError(
                LOCAL_CHECK_RESULT_OVERSIZED
            )
        with os.fdopen(descriptor, "rb", closefd=True) as stream:
            descriptor = None
            raw = stream.read(MAX_RECORD_BYTES + 1)
    except FileNotFoundError:
        return None
    except LocalCheckResultStoreError:
        raise
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise LocalCheckResultStoreError(
                LOCAL_CHECK_RESULT_SYMLINK
            ) from None
        raise LocalCheckResultStoreError(
            LOCAL_CHECK_RESULT_MALFORMED
        ) from None
    finally:
        if descriptor is not None:
            os.close(descriptor)

    if len(raw) > MAX_RECORD_BYTES:
        raise LocalCheckResultStoreError(LOCAL_CHECK_RESULT_OVERSIZED)
    return raw


def _digest_from_record(value: object) -> StreamDigest:
    if type(value) is not dict or set(value) != _DIGEST_FIELDS:
        raise LocalCheckResultStoreError(LOCAL_CHECK_RESULT_MALFORMED)
    _validate_digest_values(
        value["sha256"],
        value["bytes_seen"],
        value["bytes_read"],
        value["bytes_truncated"],
        LOCAL_CHECK_RESULT_MALFORMED,
    )
    return StreamDigest(
        sha256=value["sha256"],
        bytes_seen=value["bytes_seen"],
        bytes_read=value["bytes_read"],
        bytes_truncated=value["bytes_truncated"],
    )


def _parse_record(
    raw: bytes,
    expected_project: str,
    expected_head: str,
    expected_check: Optional[str],
) -> tuple[str, LocalCheckResult]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise LocalCheckResultStoreError(
            LOCAL_CHECK_RESULT_MALFORMED
        ) from None

    if type(data) is not dict or set(data) != _RECORD_FIELDS:
        raise LocalCheckResultStoreError(LOCAL_CHECK_RESULT_MALFORMED)
    if (
        type(data["project"]) is not str
        or type(data["head"]) is not str
        or type(data["check"]) is not str
    ):
        raise LocalCheckResultStoreError(LOCAL_CHECK_RESULT_MALFORMED)
    if (
        data["project"] != expected_project
        or data["head"] != expected_head
    ):
        raise LocalCheckResultStoreError(
            LOCAL_CHECK_RESULT_MISMATCHED
        )
    if expected_check is not None and data["check"] != expected_check:
        raise LocalCheckResultStoreError(
            LOCAL_CHECK_RESULT_MISMATCHED
        )
    if not _is_valid_check_name(data["check"]):
        raise LocalCheckResultStoreError(LOCAL_CHECK_RESULT_MALFORMED)

    duration = _validate_result_values(
        data["status"],
        data["exit_code"],
        data["duration_seconds"],
        data["execution_mode"],
        LOCAL_CHECK_RESULT_MALFORMED,
    )
    result = LocalCheckResult(
        status=data["status"],
        exit_code=data["exit_code"],
        duration_seconds=duration,
        stdout=_digest_from_record(data["stdout"]),
        stderr=_digest_from_record(data["stderr"]),
        execution_mode=data["execution_mode"],
    )
    return data["check"], result


def load_local_check_result(
    project: str,
    head: str,
    check_name: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Optional[LocalCheckResult]:
    """Load one stored result, or ``None`` when none was saved for the check."""
    validated_project = _validate_project(project)
    validated_head = _validate_head(head)
    validated_check = _validate_check_name(check_name)
    config_dir = _resolve_config_dir(env=env, home=home)
    head_dir = _check_existing_storage_tree(
        config_dir, validated_project, validated_head
    )
    if head_dir is None:
        return None
    target = head_dir / _record_filename(validated_check)

    raw = _read_record_bytes(target)
    if raw is None:
        return None
    _check, result = _parse_record(
        raw, validated_project, validated_head, validated_check
    )
    return result


def load_local_check_results(
    project: str,
    head: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Mapping[str, LocalCheckResult]:
    """Load every stored result for one project and head as a mapping."""
    validated_project = _validate_project(project)
    validated_head = _validate_head(head)
    config_dir = _resolve_config_dir(env=env, home=home)
    head_dir = _check_existing_storage_tree(
        config_dir, validated_project, validated_head
    )
    if head_dir is None:
        return {}

    try:
        names = sorted(os.listdir(head_dir))
    except OSError:
        raise LocalCheckResultStoreError(
            LOCAL_CHECK_RESULT_DIRECTORY_UNSAFE
        ) from None

    results = {}
    for name in names:
        if not name.endswith(".json"):
            continue
        raw = _read_record_bytes(head_dir / name)
        if raw is None:
            continue
        check_name, result = _parse_record(
            raw, validated_project, validated_head, None
        )
        if _record_filename(check_name) != name:
            raise LocalCheckResultStoreError(
                LOCAL_CHECK_RESULT_MISMATCHED
            )
        if check_name in results:
            raise LocalCheckResultStoreError(
                LOCAL_CHECK_RESULT_MALFORMED
            )
        results[check_name] = result
    return results


__all__ = [
    "LOCAL_CHECK_RESULTS_DIRNAME",
    "LOCAL_CHECK_RESULT_CONFIG_DIR_INVALID",
    "LOCAL_CHECK_RESULT_DIRECTORY_UNSAFE",
    "LOCAL_CHECK_RESULT_FILE_UNSAFE",
    "LOCAL_CHECK_RESULT_HEAD_INVALID",
    "LOCAL_CHECK_RESULT_HOME_INVALID",
    "LOCAL_CHECK_RESULT_MALFORMED",
    "LOCAL_CHECK_RESULT_MISMATCHED",
    "LOCAL_CHECK_RESULT_NAME_INVALID",
    "LOCAL_CHECK_RESULT_OVERSIZED",
    "LOCAL_CHECK_RESULT_PROJECT_INVALID",
    "LOCAL_CHECK_RESULT_RECORD_INVALID",
    "LOCAL_CHECK_RESULT_SYMLINK",
    "LOCAL_CHECK_RESULT_WRITE_FAILED",
    "MAX_RECORD_BYTES",
    "LocalCheckResultStoreError",
    "load_local_check_result",
    "load_local_check_results",
    "local_check_result_path",
    "result_path",
    "save_local_check_result",
]
