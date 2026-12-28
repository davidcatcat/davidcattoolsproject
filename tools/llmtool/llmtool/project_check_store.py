"""#2793 private durable store for declared project local check decisions.

A record is keyed by project, Task, full commit and trust digest.  It is
claimed atomically before checks run, updated atomically in declaration order
with each check outcome or fixed refusal, and finally given an overall
decision.  Only fixed record fields are stored: no commands, output, paths or
exception text are ever accepted or written.

The end of the output of a local check that exited with a failure is kept in a
separate private file beside the record (#5112), bound to the same four keys
and the check name.  The text is cleaned and then judged by the check on emitted
test output before it is written; refused text is never written.  This file is
for reading only: no decision is ever taken from it.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import errno
import fcntl
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile
from typing import Mapping, NoReturn, Optional, Union
import unicodedata

from llmtool import test_output_excerpts
from llmtool.local_check_runner import (
    LOCAL_EXECUTION_MODE,
    STATUS_EXITED,
    STATUS_TIMEOUT,
    LocalCheckResult,
)
from llmtool.merge_gate_decision import is_full_commit_head
from llmtool.project_key import ProjectKeyError, check_key
from llmtool.remote_check_runner import REMOTE_EXECUTION_MODE
from llmtool.user_config_paths import UserConfigDirError, user_config_dir

PROJECT_CHECK_RECORDS_DIRNAME = "project-check-records"
PROJECT_CHECK_RECORD_FILENAME = "record.json"
PROJECT_REMOTE_CHECK_RECORD_FILENAME = "remote-record.json"
PROJECT_CHECK_OUTPUT_FILENAME = "failed-output.json"
MAX_RECORD_BYTES = 65536
RECORD_SCHEMA = 1
OUTPUT_SCHEMA = 1
# Kept text of both streams together, in UTF-8 bytes.
MAX_OUTPUT_TEXT_BYTES = 4000
# Raw bytes per stream to hand to save_project_check_output.  The part before
# the kept end is only judged, never stored: a cut can drop the word that marks
# the value after it as a credential.
OUTPUT_JUDGED_BYTES = 8192

OUTCOME_PASS = "PASS"
OUTCOME_FAIL = "FAIL"
OUTCOME_NOT_FINISHED = "NOT_FINISHED"
OUTCOME_REFUSED = "REFUSED"
OUTCOMES = (OUTCOME_PASS, OUTCOME_FAIL, OUTCOME_NOT_FINISHED, OUTCOME_REFUSED)

DECISION_PASSED = "PASSED"
DECISION_FAILED = "FAILED"
DECISION_NOT_FINISHED = "NOT_FINISHED"
DECISION_REFUSED = "REFUSED"
DECISIONS = (
    DECISION_PASSED,
    DECISION_FAILED,
    DECISION_NOT_FINISHED,
    DECISION_REFUSED,
)

CLAIM_RUN = "RUN"
CLAIM_REUSE = "REUSE"
CLAIM_BLOCK = "BLOCK"

PROJECT_CHECK_PROJECT_INVALID = "PROJECT_CHECK_PROJECT_INVALID"
PROJECT_CHECK_TASK_INVALID = "PROJECT_CHECK_TASK_INVALID"
PROJECT_CHECK_HEAD_INVALID = "PROJECT_CHECK_HEAD_INVALID"
PROJECT_CHECK_TRUST_INVALID = "PROJECT_CHECK_TRUST_INVALID"
PROJECT_CHECK_NAME_INVALID = "PROJECT_CHECK_NAME_INVALID"
PROJECT_CHECK_NAMES_INVALID = "PROJECT_CHECK_NAMES_INVALID"
PROJECT_CHECK_OUTCOME_INVALID = "PROJECT_CHECK_OUTCOME_INVALID"
PROJECT_CHECK_REFUSAL_INVALID = "PROJECT_CHECK_REFUSAL_INVALID"
PROJECT_CHECK_DECISION_INVALID = "PROJECT_CHECK_DECISION_INVALID"
PROJECT_CHECK_ORDER_INVALID = "PROJECT_CHECK_ORDER_INVALID"
PROJECT_CHECK_NOT_CLAIMED = "PROJECT_CHECK_NOT_CLAIMED"
PROJECT_CHECK_COMPLETE = "PROJECT_CHECK_COMPLETE"
PROJECT_CHECK_HOME_INVALID = "PROJECT_CHECK_HOME_INVALID"
PROJECT_CHECK_CONFIG_DIR_INVALID = "PROJECT_CHECK_CONFIG_DIR_INVALID"
PROJECT_CHECK_DIRECTORY_UNSAFE = "PROJECT_CHECK_DIRECTORY_UNSAFE"
PROJECT_CHECK_FILE_UNSAFE = "PROJECT_CHECK_FILE_UNSAFE"
PROJECT_CHECK_SYMLINK = "PROJECT_CHECK_SYMLINK"
PROJECT_CHECK_OVERSIZED = "PROJECT_CHECK_OVERSIZED"
PROJECT_CHECK_MALFORMED = "PROJECT_CHECK_MALFORMED"
PROJECT_CHECK_MISMATCHED = "PROJECT_CHECK_MISMATCHED"
PROJECT_CHECK_UNREADABLE = "PROJECT_CHECK_UNREADABLE"
PROJECT_CHECK_WRITE_FAILED = "PROJECT_CHECK_WRITE_FAILED"

_RECORD_FIELDS = frozenset({
    "schema",
    "project",
    "task",
    "head",
    "trust_digest",
    "checks",
    "entries",
    "decision",
})
_ENTRY_FIELDS = frozenset({"check", "outcome", "refusal"})
_OUTPUT_FIELDS = frozenset({
    "schema",
    "project",
    "task",
    "head",
    "trust_digest",
    "check",
    "exit_code",
    "withheld",
    "stdout",
    "stderr",
    "stdout_cut",
    "stderr_cut",
})
# Terminal sequences: operating system commands, colours and cursor moves, and
# the short escapes.
_TERMINAL_SEQUENCE = re.compile(
    r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|\x1b[ -/]*[0-~]"
)
_REPLACEMENT = "\ufffd"
_HEX = frozenset("0123456789abcdef")
_TASK_FIRST = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
)
_TASK_CHARS = _TASK_FIRST | frozenset("._-")
_REFUSAL_FIRST = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_REFUSAL_CHARS = _REFUSAL_FIRST | frozenset("0123456789_")
_MAX_TASK_CHARS = 128
_MAX_REFUSAL_CHARS = 96


class ProjectCheckStoreError(ValueError):
    """Sanitized project-check store refusal; ``code`` is the only detail."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class _RecordAlreadyExists(Exception):
    pass


@dataclass(frozen=True)
class ProjectCheckEntry:
    check: str
    outcome: str
    refusal: Optional[str] = None


@dataclass(frozen=True)
class ProjectCheckRecord:
    project: str
    task: str
    head: str
    trust_digest: str
    checks: tuple[str, ...]
    entries: tuple[ProjectCheckEntry, ...]
    decision: Optional[str]

    @property
    def complete(self) -> bool:
        return self.decision is not None


@dataclass(frozen=True)
class ProjectCheckOutput:
    """The kept end of a failed check's output; ``withheld`` means no text."""

    check: str
    exit_code: int
    withheld: bool = False
    stdout: str = ""
    stderr: str = ""
    stdout_cut: bool = False
    stderr_cut: bool = False


@dataclass(frozen=True)
class ProjectCheckClaim:
    action: str
    decision: Optional[str] = None


def _validate_project(project: object) -> str:
    try:
        return check_key(project)
    except ProjectKeyError:
        raise ProjectCheckStoreError(PROJECT_CHECK_PROJECT_INVALID) from None


def _validate_task(task: object) -> str:
    if (
        type(task) is not str
        or not 1 <= len(task) <= _MAX_TASK_CHARS
        or task[0] not in _TASK_FIRST
        or any(ch not in _TASK_CHARS for ch in task)
    ):
        raise ProjectCheckStoreError(PROJECT_CHECK_TASK_INVALID)
    return task


def _validate_head(head: object) -> str:
    if not is_full_commit_head(head):
        raise ProjectCheckStoreError(PROJECT_CHECK_HEAD_INVALID)
    return head


def _validate_trust_digest(trust_digest: object) -> str:
    if (
        type(trust_digest) is not str
        or len(trust_digest) != 64
        or any(ch not in _HEX for ch in trust_digest)
    ):
        raise ProjectCheckStoreError(PROJECT_CHECK_TRUST_INVALID)
    return trust_digest


def _is_valid_check_name(value: object) -> bool:
    return (
        type(value) is str
        and bool(value)
        and not value.isspace()
        and not any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)
    )


def _validate_check_name(check_name: object) -> str:
    if not _is_valid_check_name(check_name):
        raise ProjectCheckStoreError(PROJECT_CHECK_NAME_INVALID)
    return check_name


def _validate_check_names(check_names: object) -> tuple[str, ...]:
    if type(check_names) not in (list, tuple) or not check_names:
        raise ProjectCheckStoreError(PROJECT_CHECK_NAMES_INVALID)
    validated = []
    seen = set()
    for name in check_names:
        _validate_check_name(name)
        if name in seen:
            raise ProjectCheckStoreError(PROJECT_CHECK_NAMES_INVALID)
        seen.add(name)
        validated.append(name)
    return tuple(validated)


def _is_fixed_refusal(value: object) -> bool:
    return (
        type(value) is str
        and 1 <= len(value) <= _MAX_REFUSAL_CHARS
        and value[0] in _REFUSAL_FIRST
        and all(ch in _REFUSAL_CHARS for ch in value)
    )


def _validate_outcome(
    outcome: object, refusal: object = None
) -> tuple[str, Optional[str]]:
    if type(outcome) is not str or outcome not in OUTCOMES:
        raise ProjectCheckStoreError(PROJECT_CHECK_OUTCOME_INVALID)
    if outcome == OUTCOME_REFUSED:
        if not _is_fixed_refusal(refusal):
            raise ProjectCheckStoreError(PROJECT_CHECK_REFUSAL_INVALID)
        return outcome, refusal
    if refusal is not None:
        raise ProjectCheckStoreError(PROJECT_CHECK_OUTCOME_INVALID)
    return outcome, None


def _validate_decision(decision: object) -> str:
    if type(decision) is not str or decision not in DECISIONS:
        raise ProjectCheckStoreError(PROJECT_CHECK_DECISION_INVALID)
    return decision


def outcome_from_result(result: object) -> str:
    """Map a runner result to a fixed stored outcome word."""
    if type(result) is not LocalCheckResult:
        raise ProjectCheckStoreError(PROJECT_CHECK_OUTCOME_INVALID)
    if result.execution_mode != LOCAL_EXECUTION_MODE:
        raise ProjectCheckStoreError(PROJECT_CHECK_OUTCOME_INVALID)
    if result.status == STATUS_EXITED:
        if type(result.exit_code) is not int:
            raise ProjectCheckStoreError(PROJECT_CHECK_OUTCOME_INVALID)
        return OUTCOME_PASS if result.exit_code == 0 else OUTCOME_FAIL
    if result.status == STATUS_TIMEOUT:
        if result.exit_code is not None:
            raise ProjectCheckStoreError(PROJECT_CHECK_OUTCOME_INVALID)
        return OUTCOME_NOT_FINISHED
    raise ProjectCheckStoreError(PROJECT_CHECK_OUTCOME_INVALID)


def remote_outcome_from_result(result: object) -> str:
    """Map a remote runner result to a fixed stored outcome word."""
    if type(result) is not LocalCheckResult:
        raise ProjectCheckStoreError(PROJECT_CHECK_OUTCOME_INVALID)
    if result.execution_mode != REMOTE_EXECUTION_MODE:
        raise ProjectCheckStoreError(PROJECT_CHECK_OUTCOME_INVALID)
    if result.status == STATUS_EXITED:
        if type(result.exit_code) is not int:
            raise ProjectCheckStoreError(PROJECT_CHECK_OUTCOME_INVALID)
        return OUTCOME_PASS if result.exit_code == 0 else OUTCOME_FAIL
    if result.status == STATUS_TIMEOUT:
        if result.exit_code is not None:
            raise ProjectCheckStoreError(PROJECT_CHECK_OUTCOME_INVALID)
        return OUTCOME_NOT_FINISHED
    raise ProjectCheckStoreError(PROJECT_CHECK_OUTCOME_INVALID)


def _entries_follow_checks(
    checks: tuple[str, ...],
    entries: tuple[ProjectCheckEntry, ...],
    decision: Optional[str],
) -> bool:
    if len(entries) > len(checks):
        return False
    for index, entry in enumerate(entries):
        if entry.check != checks[index]:
            return False
        if entry.outcome != OUTCOME_PASS and index != len(entries) - 1:
            return False
    if decision is None:
        return True
    if decision == DECISION_PASSED:
        return len(entries) == len(checks) and all(
            entry.outcome == OUTCOME_PASS for entry in entries
        )
    if decision == DECISION_FAILED:
        return bool(entries) and entries[-1].outcome == OUTCOME_FAIL
    if decision == DECISION_NOT_FINISHED:
        return bool(entries) and entries[-1].outcome == OUTCOME_NOT_FINISHED
    if decision == DECISION_REFUSED:
        return not entries or entries[-1].outcome == OUTCOME_REFUSED
    return False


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
                raise ProjectCheckStoreError(
                    PROJECT_CHECK_HOME_INVALID
                ) from None
        effective_home = raw_home
    else:
        effective_home = os.fspath(home)
    if (
        type(effective_home) is not str
        or not effective_home
        or not PurePosixPath(effective_home).is_absolute()
    ):
        raise ProjectCheckStoreError(PROJECT_CHECK_HOME_INVALID)
    try:
        resolved = user_config_dir(effective_env, effective_home)
    except UserConfigDirError:
        raise ProjectCheckStoreError(
            PROJECT_CHECK_CONFIG_DIR_INVALID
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
        raise ProjectCheckStoreError(PROJECT_CHECK_SYMLINK) from None
    if exc.errno == errno.ENOTDIR:
        try:
            if stat.S_ISLNK(os.lstat(path).st_mode):
                raise ProjectCheckStoreError(PROJECT_CHECK_SYMLINK) from None
        except OSError:
            pass
    raise ProjectCheckStoreError(PROJECT_CHECK_DIRECTORY_UNSAFE) from None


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
        raise ProjectCheckStoreError(PROJECT_CHECK_DIRECTORY_UNSAFE)
    if require_owner_only and (stat.S_IMODE(info.st_mode) & 0o077) != 0:
        raise ProjectCheckStoreError(PROJECT_CHECK_DIRECTORY_UNSAFE)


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
        raise ProjectCheckStoreError(
            PROJECT_CHECK_DIRECTORY_UNSAFE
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
        raise ProjectCheckStoreError(PROJECT_CHECK_DIRECTORY_UNSAFE)


def _record_directory_parts(
    project: str, task: str, head: str, trust_digest: str
) -> tuple[str, ...]:
    return (
        PROJECT_CHECK_RECORDS_DIRNAME,
        project,
        task,
        head,
        trust_digest,
    )


def _ensure_storage_tree(
    config_dir: Path, project: str, task: str, head: str, trust_digest: str
) -> Path:
    parent = config_dir.parent
    if parent != config_dir and parent != Path("/"):
        _ensure_private_directory(parent, require_owner_only=False)
    _ensure_private_directory(config_dir, require_owner_only=True)
    directory = config_dir
    for part in _record_directory_parts(project, task, head, trust_digest):
        directory = directory / part
        _ensure_private_directory(directory, require_owner_only=True)
    return directory


def _check_existing_storage_tree(
    config_dir: Path, project: str, task: str, head: str, trust_digest: str
) -> Optional[Path]:
    directory = config_dir
    directories = [directory]
    for part in _record_directory_parts(project, task, head, trust_digest):
        directory = directory / part
        directories.append(directory)
    for entry in directories:
        try:
            _check_existing_directory(entry, require_owner_only=True)
        except FileNotFoundError:
            return None
    return directory


def project_check_record_path(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Path:
    """Return the path for one stored project check record (no I/O)."""
    validated_project = _validate_project(project)
    validated_task = _validate_task(task)
    validated_head = _validate_head(head)
    validated_trust = _validate_trust_digest(trust_digest)
    config_dir = _resolve_config_dir(env=env, home=home)
    trust_dir = config_dir
    for part in _record_directory_parts(
        validated_project, validated_task, validated_head, validated_trust
    ):
        trust_dir = trust_dir / part
    return trust_dir / PROJECT_CHECK_RECORD_FILENAME


def _serialize(record: ProjectCheckRecord) -> bytes:
    payload = {
        "schema": RECORD_SCHEMA,
        "project": record.project,
        "task": record.task,
        "head": record.head,
        "trust_digest": record.trust_digest,
        "checks": list(record.checks),
        "entries": [
            {
                "check": entry.check,
                "outcome": entry.outcome,
                "refusal": entry.refusal,
            }
            for entry in record.entries
        ],
        "decision": record.decision,
    }
    return (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")


def _serialize_checked(record: ProjectCheckRecord) -> bytes:
    raw = _serialize(record)
    if len(raw) > MAX_RECORD_BYTES:
        raise ProjectCheckStoreError(PROJECT_CHECK_OVERSIZED)
    return raw


def _check_update_target(target: Path) -> bool:
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return False
    except OSError:
        raise ProjectCheckStoreError(PROJECT_CHECK_WRITE_FAILED) from None
    if stat.S_ISLNK(info.st_mode):
        raise ProjectCheckStoreError(PROJECT_CHECK_SYMLINK)
    if not stat.S_ISREG(info.st_mode):
        raise ProjectCheckStoreError(PROJECT_CHECK_FILE_UNSAFE)
    if info.st_uid != os.geteuid() or (
        stat.S_IMODE(info.st_mode) & 0o077
    ) != 0:
        raise ProjectCheckStoreError(PROJECT_CHECK_FILE_UNSAFE)
    return True


def _write_atomic(target: Path, raw: bytes, *, create_only: bool) -> None:
    directory = target.parent
    descriptor = None
    temp_path = None
    try:
        descriptor, temp_name = tempfile.mkstemp(
            prefix=".project-check-", dir=directory
        )
        temp_path = Path(temp_name)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=True) as stream:
            descriptor = None
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if create_only:
            try:
                os.link(temp_path, target)
            except FileExistsError:
                raise _RecordAlreadyExists() from None
            try:
                os.unlink(temp_path)
            except OSError:
                pass
            temp_path = None
        else:
            os.replace(temp_path, target)
            temp_path = None
    except (ProjectCheckStoreError, _RecordAlreadyExists):
        raise
    except OSError:
        raise ProjectCheckStoreError(PROJECT_CHECK_WRITE_FAILED) from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def _read_record_bytes(
    target: Path, *, single_link: bool = False
) -> Optional[bytes]:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    descriptor = None
    try:
        descriptor = os.open(target, flags)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
        if single_link and info.st_nlink != 1:
            raise ProjectCheckStoreError(PROJECT_CHECK_FILE_UNSAFE)
        if info.st_uid != os.geteuid() or (
            stat.S_IMODE(info.st_mode) & 0o077
        ) != 0:
            raise ProjectCheckStoreError(PROJECT_CHECK_FILE_UNSAFE)
        if info.st_size > MAX_RECORD_BYTES:
            raise ProjectCheckStoreError(PROJECT_CHECK_OVERSIZED)
        with os.fdopen(descriptor, "rb", closefd=True) as stream:
            descriptor = None
            raw = stream.read(MAX_RECORD_BYTES + 1)
    except FileNotFoundError:
        return None
    except ProjectCheckStoreError:
        raise
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ProjectCheckStoreError(PROJECT_CHECK_SYMLINK) from None
        raise ProjectCheckStoreError(PROJECT_CHECK_UNREADABLE) from None
    finally:
        if descriptor is not None:
            os.close(descriptor)

    if len(raw) > MAX_RECORD_BYTES:
        raise ProjectCheckStoreError(PROJECT_CHECK_OVERSIZED)
    return raw


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _parse_record(
    raw: bytes,
    expected_project: str,
    expected_task: str,
    expected_head: str,
    expected_trust: str,
) -> ProjectCheckRecord:
    try:
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED) from None

    if type(data) is not dict or set(data) != _RECORD_FIELDS:
        raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
    if type(data["schema"]) is not int or data["schema"] != RECORD_SCHEMA:
        raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)

    expected_values = (
        ("project", expected_project),
        ("task", expected_task),
        ("head", expected_head),
        ("trust_digest", expected_trust),
    )
    for field, expected in expected_values:
        value = data[field]
        if type(value) is not str:
            raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
        if value != expected:
            raise ProjectCheckStoreError(PROJECT_CHECK_MISMATCHED)

    checks_raw = data["checks"]
    if type(checks_raw) is not list or not checks_raw:
        raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
    checks = []
    seen = set()
    for name in checks_raw:
        if not _is_valid_check_name(name) or name in seen:
            raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
        seen.add(name)
        checks.append(name)

    entries_raw = data["entries"]
    if type(entries_raw) is not list:
        raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
    entries = []
    for item in entries_raw:
        if type(item) is not dict or set(item) != _ENTRY_FIELDS:
            raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
        check = item["check"]
        outcome = item["outcome"]
        refusal = item["refusal"]
        if type(check) is not str or not _is_valid_check_name(check):
            raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
        if type(outcome) is not str or outcome not in OUTCOMES:
            raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
        if outcome == OUTCOME_REFUSED:
            if not _is_fixed_refusal(refusal):
                raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
        elif refusal is not None:
            raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
        entries.append(
            ProjectCheckEntry(check=check, outcome=outcome, refusal=refusal)
        )

    decision = data["decision"]
    if decision is not None:
        if type(decision) is not str or decision not in DECISIONS:
            raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)

    checks_tuple = tuple(checks)
    entries_tuple = tuple(entries)
    if not _entries_follow_checks(checks_tuple, entries_tuple, decision):
        raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)

    return ProjectCheckRecord(
        project=expected_project,
        task=expected_task,
        head=expected_head,
        trust_digest=expected_trust,
        checks=checks_tuple,
        entries=entries_tuple,
        decision=decision,
    )


def _load_validated(
    config_dir: Path,
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    filename: str = PROJECT_CHECK_RECORD_FILENAME,
) -> Optional[ProjectCheckRecord]:
    trust_dir = _check_existing_storage_tree(
        config_dir, project, task, head, trust_digest
    )
    if trust_dir is None:
        return None
    target = trust_dir / filename
    raw = _read_record_bytes(target)
    if raw is None:
        return None
    return _parse_record(raw, project, task, head, trust_digest)


def load_project_check_record(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Optional[ProjectCheckRecord]:
    """Load one record, or ``None`` when none exists for the four keys."""
    validated_project = _validate_project(project)
    validated_task = _validate_task(task)
    validated_head = _validate_head(head)
    validated_trust = _validate_trust_digest(trust_digest)
    config_dir = _resolve_config_dir(env=env, home=home)
    return _load_validated(
        config_dir,
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
    )


def _claim_local_existing(
    config_dir: Path,
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    checks: tuple[str, ...],
    record: ProjectCheckRecord,
) -> ProjectCheckClaim:
    if record.checks != checks:
        raise ProjectCheckStoreError(PROJECT_CHECK_MISMATCHED)
    if record.decision in (
        DECISION_PASSED,
        DECISION_FAILED,
        DECISION_NOT_FINISHED,
    ):
        return ProjectCheckClaim(CLAIM_REUSE, record.decision)
    if record.decision is None:
        return ProjectCheckClaim(CLAIM_BLOCK)
    # The refusal cause lay outside the code, so every check runs again from
    # the first one: take the decision and every earlier entry away.
    entries = ()
    trust_dir = config_dir
    for part in _record_directory_parts(project, task, head, trust_digest):
        trust_dir = trust_dir / part
    target = trust_dir / PROJECT_CHECK_RECORD_FILENAME
    updated = ProjectCheckRecord(
        project=record.project,
        task=record.task,
        head=record.head,
        trust_digest=record.trust_digest,
        checks=record.checks,
        entries=entries,
        decision=None,
    )
    _write_update(target, updated)
    return ProjectCheckClaim(CLAIM_RUN)


def claim_project_check_record(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    check_names: object,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> ProjectCheckClaim:
    """Atomically claim the record before checks run.

    ``CLAIM_RUN`` means a fresh record was claimed, or a refused local one had
    its decision and every entry cleared for a retry.  ``CLAIM_REUSE`` carries
    a stored pass, failure or not-finished decision for the same four keys.
    ``CLAIM_BLOCK`` means a partial or interrupted record already exists and
    must block a rerun.
    """
    validated_project = _validate_project(project)
    validated_task = _validate_task(task)
    validated_head = _validate_head(head)
    validated_trust = _validate_trust_digest(trust_digest)
    validated_checks = _validate_check_names(check_names)
    config_dir = _resolve_config_dir(env=env, home=home)

    existing = _load_validated(
        config_dir,
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
    )
    if existing is not None:
        return _claim_local_existing(
            config_dir,
            validated_project,
            validated_task,
            validated_head,
            validated_trust,
            validated_checks,
            existing,
        )

    trust_dir = _ensure_storage_tree(
        config_dir,
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
    )
    target = trust_dir / PROJECT_CHECK_RECORD_FILENAME
    record = ProjectCheckRecord(
        project=validated_project,
        task=validated_task,
        head=validated_head,
        trust_digest=validated_trust,
        checks=validated_checks,
        entries=(),
        decision=None,
    )
    raw = _serialize_checked(record)
    try:
        _write_atomic(target, raw, create_only=True)
    except _RecordAlreadyExists:
        existing = _load_validated(
            config_dir,
            validated_project,
            validated_task,
            validated_head,
            validated_trust,
        )
        if existing is None:
            raise ProjectCheckStoreError(
                PROJECT_CHECK_WRITE_FAILED
            ) from None
        return _claim_local_existing(
            config_dir,
            validated_project,
            validated_task,
            validated_head,
            validated_trust,
            validated_checks,
            existing,
        )
    return ProjectCheckClaim(CLAIM_RUN)


def _load_for_update(
    validated_project: str,
    validated_task: str,
    validated_head: str,
    validated_trust: str,
    env: Optional[Mapping[str, str]],
    home: Optional[Union[str, os.PathLike[str]]],
    filename: str = PROJECT_CHECK_RECORD_FILENAME,
) -> tuple[Path, ProjectCheckRecord, Path]:
    config_dir = _resolve_config_dir(env=env, home=home)
    record = _load_validated(
        config_dir,
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
        filename,
    )
    if record is None:
        raise ProjectCheckStoreError(PROJECT_CHECK_NOT_CLAIMED)
    trust_dir = config_dir
    for part in _record_directory_parts(
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
    ):
        trust_dir = trust_dir / part
    return config_dir, record, trust_dir / filename


def _write_update(target: Path, record: ProjectCheckRecord) -> None:
    if not _check_update_target(target):
        raise ProjectCheckStoreError(PROJECT_CHECK_NOT_CLAIMED)
    _write_atomic(target, _serialize_checked(record), create_only=False)


def save_project_check_outcome(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    check_name: str,
    outcome: str,
    *,
    refusal: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> ProjectCheckRecord:
    """Save the next check outcome or fixed refusal in declaration order."""
    validated_project = _validate_project(project)
    validated_task = _validate_task(task)
    validated_head = _validate_head(head)
    validated_trust = _validate_trust_digest(trust_digest)
    validated_check = _validate_check_name(check_name)
    validated_outcome, validated_refusal = _validate_outcome(outcome, refusal)

    _config_dir, record, target = _load_for_update(
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
        env,
        home,
    )
    if record.decision is not None:
        raise ProjectCheckStoreError(PROJECT_CHECK_COMPLETE)
    if record.entries and record.entries[-1].outcome != OUTCOME_PASS:
        raise ProjectCheckStoreError(PROJECT_CHECK_ORDER_INVALID)
    index = len(record.entries)
    if index >= len(record.checks):
        raise ProjectCheckStoreError(PROJECT_CHECK_ORDER_INVALID)
    if record.checks[index] != validated_check:
        raise ProjectCheckStoreError(PROJECT_CHECK_ORDER_INVALID)

    entries = record.entries + (
        ProjectCheckEntry(
            check=validated_check,
            outcome=validated_outcome,
            refusal=validated_refusal,
        ),
    )
    updated = ProjectCheckRecord(
        project=record.project,
        task=record.task,
        head=record.head,
        trust_digest=record.trust_digest,
        checks=record.checks,
        entries=entries,
        decision=None,
    )
    _write_update(target, updated)
    return updated


def save_project_check_result(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    check_name: str,
    result: object,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> ProjectCheckRecord:
    """Save the fixed outcome of one runner result in declaration order."""
    validated_project = _validate_project(project)
    validated_task = _validate_task(task)
    validated_head = _validate_head(head)
    validated_trust = _validate_trust_digest(trust_digest)
    validated_check = _validate_check_name(check_name)
    validated_outcome = outcome_from_result(result)
    return save_project_check_outcome(
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
        validated_check,
        validated_outcome,
        env=env,
        home=home,
    )


def save_project_check_refusal(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    check_name: str,
    refusal_code: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> ProjectCheckRecord:
    """Save one check's fixed refusal code in declaration order."""
    validated_project = _validate_project(project)
    validated_task = _validate_task(task)
    validated_head = _validate_head(head)
    validated_trust = _validate_trust_digest(trust_digest)
    validated_check = _validate_check_name(check_name)
    validated_outcome, validated_refusal = _validate_outcome(
        OUTCOME_REFUSED, refusal_code
    )
    return save_project_check_outcome(
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
        validated_check,
        validated_outcome,
        refusal=validated_refusal,
        env=env,
        home=home,
    )


def save_project_check_decision(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    decision: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> ProjectCheckRecord:
    """Save the overall decision after validating saved check entries."""
    validated_project = _validate_project(project)
    validated_task = _validate_task(task)
    validated_head = _validate_head(head)
    validated_trust = _validate_trust_digest(trust_digest)
    validated_decision = _validate_decision(decision)

    _config_dir, record, target = _load_for_update(
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
        env,
        home,
    )
    if record.decision is not None:
        raise ProjectCheckStoreError(PROJECT_CHECK_COMPLETE)
    if not _entries_follow_checks(
        record.checks, record.entries, validated_decision
    ):
        raise ProjectCheckStoreError(PROJECT_CHECK_DECISION_INVALID)
    updated = ProjectCheckRecord(
        project=record.project,
        task=record.task,
        head=record.head,
        trust_digest=record.trust_digest,
        checks=record.checks,
        entries=record.entries,
        decision=validated_decision,
    )
    _write_update(target, updated)
    return updated


def _validated_record_keys(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
) -> tuple[str, str, str, str]:
    return (
        _validate_project(project),
        _validate_task(task),
        _validate_head(head),
        _validate_trust_digest(trust_digest),
    )


def _clean_output(text: str, mark: str = _REPLACEMENT, gap: str = "") -> str:
    """Drop terminal sequences and replace every other control character."""
    text = _TERMINAL_SEQUENCE.sub(gap, text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(
        mark
        if ch not in "\n\t"
        and unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Zl", "Zp")
        else ch
        for ch in text
    )


def _decode_output(raw: bytes, cut: bool) -> str:
    if cut:
        # The front may lie inside a character: drop what is left of it.
        start = 0
        while start < min(3, len(raw)) and raw[start] & 0xC0 == 0x80:
            start += 1
        raw = raw[start:]
    return raw.decode("utf-8", errors="replace")


def _output_end(text: str, limit: int) -> tuple[str, bool]:
    """Return the end of ``text`` in at most ``limit`` bytes, and if it was cut."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text, False
    return raw[-limit:].decode("utf-8", errors="ignore"), True


def _output_refused(text: str) -> bool:
    return bool(test_output_excerpts._emitted_json_sensitive(text))


def _validate_exit_code(exit_code: object) -> int:
    if (
        type(exit_code) is not int
        or exit_code == 0
        or not -255 <= exit_code <= 255
    ):
        raise ProjectCheckStoreError(PROJECT_CHECK_OUTCOME_INVALID)
    return exit_code


def _build_output(
    check: str,
    exit_code: int,
    stdout: bytes,
    stderr: bytes,
    stdout_cut: bool,
    stderr_cut: bool,
) -> ProjectCheckOutput:
    raw = (_decode_output(stdout, stdout_cut), _decode_output(stderr, stderr_cut))
    out, err = (_clean_output(text) for text in raw)
    # A short stream leaves its share to the other one.
    half = MAX_OUTPUT_TEXT_BYTES // 2
    out_limit = max(half, MAX_OUTPUT_TEXT_BYTES - len(err.encode("utf-8")))
    err_limit = max(half, MAX_OUTPUT_TEXT_BYTES - len(out.encode("utf-8")))
    kept_out, out_short = _output_end(out, out_limit)
    kept_err, err_short = _output_end(err, err_limit)
    # Judge the exact kept text and all that was handed over.  A control
    # character can split a word or stand right before it, so the full text is
    # also judged with these characters dropped and with a space for each.
    judged = (
        (kept_out, kept_err),
        (out, err),
        tuple(_clean_output(text, "", "") for text in raw),
        tuple(_clean_output(text, " ", " ") for text in raw),
    )
    if any(_output_refused("\n".join(pair)) for pair in judged):
        return ProjectCheckOutput(check, exit_code, withheld=True)
    return ProjectCheckOutput(
        check,
        exit_code,
        stdout=kept_out,
        stderr=kept_err,
        stdout_cut=stdout_cut or out_short,
        stderr_cut=stderr_cut or err_short,
    )


def _parse_output(
    raw: bytes, keys: tuple[str, str, str, str], check: str
) -> ProjectCheckOutput:
    try:
        data = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys
        )
    except (UnicodeDecodeError, RecursionError, ValueError):
        raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED) from None
    if (
        type(data) is not dict
        or set(data) != _OUTPUT_FIELDS
        or type(data["schema"]) is not int
        or data["schema"] != OUTPUT_SCHEMA
    ):
        raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
    bound = tuple(
        data[field] for field in ("project", "task", "head", "trust_digest", "check")
    )
    if any(type(value) is not str for value in bound):
        raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
    if bound != (*keys, check):
        raise ProjectCheckStoreError(PROJECT_CHECK_MISMATCHED)
    texts = data["stdout"], data["stderr"]
    flags = data["withheld"], data["stdout_cut"], data["stderr_cut"]
    if (
        any(type(text) is not str for text in texts)
        or any(type(flag) is not bool for flag in flags)
        or any(_clean_output(text) != text for text in texts)
        or sum(len(text.encode("utf-8")) for text in texts) > MAX_OUTPUT_TEXT_BYTES
        or (data["withheld"] and any((*texts, *flags[1:])))
    ):
        raise ProjectCheckStoreError(PROJECT_CHECK_MALFORMED)
    exit_code = _validate_exit_code(data["exit_code"])
    if not data["withheld"] and _output_refused("\n".join(texts)):
        return ProjectCheckOutput(check, exit_code, withheld=True)
    return ProjectCheckOutput(check, exit_code, data["withheld"], *texts, *flags[1:])


def project_check_output_path(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Path:
    """Return the path of the kept output beside the local record (no I/O)."""
    record = project_check_record_path(
        project, task, head, trust_digest, env=env, home=home
    )
    return record.with_name(PROJECT_CHECK_OUTPUT_FILENAME)


def discard_project_check_output(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> None:
    """Remove a kept output left by an earlier run; a link stays and is refused."""
    keys = _validated_record_keys(project, task, head, trust_digest)
    directory = _check_existing_storage_tree(
        _resolve_config_dir(env=env, home=home), *keys
    )
    if directory is None:
        return
    target = directory / PROJECT_CHECK_OUTPUT_FILENAME
    try:
        if stat.S_ISREG(os.lstat(target).st_mode):
            os.unlink(target)
    except FileNotFoundError:
        pass
    except OSError:
        raise ProjectCheckStoreError(PROJECT_CHECK_WRITE_FAILED) from None


def save_project_check_output(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    check_name: str,
    exit_code: int,
    stdout: bytes,
    stderr: bytes,
    *,
    stdout_cut: bool = False,
    stderr_cut: bool = False,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> ProjectCheckOutput:
    """Clean, judge and store the end of one failed local check's output.

    ``stdout`` and ``stderr`` are the last raw bytes of the streams, and the
    ``*_cut`` flags say that earlier bytes are missing.  Returns what was
    stored; refused text is replaced by the ``withheld`` mark.
    """
    keys = _validated_record_keys(project, task, head, trust_digest)
    check = _validate_check_name(check_name)
    output = _build_output(
        check, _validate_exit_code(exit_code), stdout, stderr, stdout_cut, stderr_cut
    )
    _config_dir, record, record_path = _load_for_update(*keys, env, home)
    if not record.entries or record.entries[-1] != ProjectCheckEntry(
        check, OUTCOME_FAIL
    ):
        raise ProjectCheckStoreError(PROJECT_CHECK_ORDER_INVALID)
    payload = {
        "schema": OUTPUT_SCHEMA,
        "project": record.project,
        "task": record.task,
        "head": record.head,
        "trust_digest": record.trust_digest,
        "check": output.check,
        "exit_code": output.exit_code,
        "withheld": output.withheld,
        "stdout": output.stdout,
        "stderr": output.stderr,
        "stdout_cut": output.stdout_cut,
        "stderr_cut": output.stderr_cut,
    }
    raw = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
    if len(raw) > MAX_RECORD_BYTES:
        raise ProjectCheckStoreError(PROJECT_CHECK_OVERSIZED)
    target = record_path.with_name(PROJECT_CHECK_OUTPUT_FILENAME)
    _check_update_target(target)
    _write_atomic(target, raw, create_only=False)
    return output


def load_project_check_output(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    check_name: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Optional[ProjectCheckOutput]:
    """Load the kept output of one failed check, or ``None`` when none exists."""
    keys = _validated_record_keys(project, task, head, trust_digest)
    check = _validate_check_name(check_name)
    directory = _check_existing_storage_tree(
        _resolve_config_dir(env=env, home=home), *keys
    )
    if directory is None:
        return None
    raw = _read_record_bytes(
        directory / PROJECT_CHECK_OUTPUT_FILENAME, single_link=True
    )
    return None if raw is None else _parse_output(raw, keys, check)


def project_remote_check_record_path(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Path:
    """Return the path for one stored remote check record (no I/O)."""
    validated_project, validated_task, validated_head, validated_trust = (
        _validated_record_keys(project, task, head, trust_digest)
    )
    config_dir = _resolve_config_dir(env=env, home=home)
    trust_dir = config_dir
    for part in _record_directory_parts(
        validated_project, validated_task, validated_head, validated_trust
    ):
        trust_dir = trust_dir / part
    return trust_dir / PROJECT_REMOTE_CHECK_RECORD_FILENAME


@contextmanager
def _lock_record_directory(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
):
    validated_project, validated_task, validated_head, validated_trust = (
        _validated_record_keys(project, task, head, trust_digest)
    )
    config_dir = _resolve_config_dir(env=env, home=home)
    trust_dir = _ensure_storage_tree(
        config_dir,
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
    )
    descriptor = None
    try:
        descriptor = os.open(trust_dir, _dir_open_flags())
        info = os.fstat(descriptor)
        if (
            not stat.S_ISDIR(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o700
            or info.st_uid != os.geteuid()
        ):
            raise ProjectCheckStoreError(PROJECT_CHECK_DIRECTORY_UNSAFE)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        except OSError:
            raise ProjectCheckStoreError(PROJECT_CHECK_DIRECTORY_UNSAFE) from None
    except ProjectCheckStoreError:
        if descriptor is not None:
            os.close(descriptor)
        raise
    except OSError as exc:
        if descriptor is not None:
            os.close(descriptor)
        _raise_directory_open_error(trust_dir, exc)
    try:
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(descriptor)


@contextmanager
def lock_project_check_record(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
):
    """Hold an exclusive lock on one local record directory until exit.

    The lock is tied to an open directory descriptor, so a killed process
    releases it and a later call can proceed without a stale marker.
    """
    with _lock_record_directory(
        project, task, head, trust_digest, env=env, home=home
    ):
        yield


@contextmanager
def lock_project_remote_check_record(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
):
    """Hold an exclusive lock on one remote record directory until exit.

    The lock is tied to an open directory descriptor, so a killed process
    releases it and a later call can proceed without a stale marker.
    """
    with _lock_record_directory(
        project, task, head, trust_digest, env=env, home=home
    ):
        yield


def load_project_remote_check_record(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> Optional[ProjectCheckRecord]:
    """Load the remote record, or ``None`` when none exists."""
    validated_project, validated_task, validated_head, validated_trust = (
        _validated_record_keys(project, task, head, trust_digest)
    )
    config_dir = _resolve_config_dir(env=env, home=home)
    return _load_validated(
        config_dir,
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
        PROJECT_REMOTE_CHECK_RECORD_FILENAME,
    )


def _claim_remote_existing(
    config_dir: Path,
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    checks: tuple[str, ...],
    record: ProjectCheckRecord,
) -> ProjectCheckClaim:
    if record.checks != checks:
        raise ProjectCheckStoreError(PROJECT_CHECK_MISMATCHED)
    if record.decision in (
        DECISION_PASSED,
        DECISION_FAILED,
        DECISION_NOT_FINISHED,
    ):
        return ProjectCheckClaim(CLAIM_REUSE, record.decision)
    entries = record.entries
    if entries and entries[-1].outcome == OUTCOME_REFUSED:
        entries = entries[:-1]
    if record.decision is not None or entries != record.entries:
        trust_dir = config_dir
        for part in _record_directory_parts(project, task, head, trust_digest):
            trust_dir = trust_dir / part
        target = trust_dir / PROJECT_REMOTE_CHECK_RECORD_FILENAME
        updated = ProjectCheckRecord(
            project=record.project,
            task=record.task,
            head=record.head,
            trust_digest=record.trust_digest,
            checks=record.checks,
            entries=entries,
            decision=None,
        )
        _write_update(target, updated)
    return ProjectCheckClaim(CLAIM_RUN)


def claim_project_remote_check_record(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    check_names: object,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> ProjectCheckClaim:
    """Claim the remote record; a refusal tail is cleared for a retry."""
    validated_project, validated_task, validated_head, validated_trust = (
        _validated_record_keys(project, task, head, trust_digest)
    )
    validated_checks = _validate_check_names(check_names)
    config_dir = _resolve_config_dir(env=env, home=home)

    existing = _load_validated(
        config_dir,
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
        PROJECT_REMOTE_CHECK_RECORD_FILENAME,
    )
    if existing is not None:
        return _claim_remote_existing(
            config_dir,
            validated_project,
            validated_task,
            validated_head,
            validated_trust,
            validated_checks,
            existing,
        )

    trust_dir = _ensure_storage_tree(
        config_dir,
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
    )
    target = trust_dir / PROJECT_REMOTE_CHECK_RECORD_FILENAME
    record = ProjectCheckRecord(
        project=validated_project,
        task=validated_task,
        head=validated_head,
        trust_digest=validated_trust,
        checks=validated_checks,
        entries=(),
        decision=None,
    )
    raw = _serialize_checked(record)
    try:
        _write_atomic(target, raw, create_only=True)
    except _RecordAlreadyExists:
        existing = _load_validated(
            config_dir,
            validated_project,
            validated_task,
            validated_head,
            validated_trust,
            PROJECT_REMOTE_CHECK_RECORD_FILENAME,
        )
        if existing is None:
            raise ProjectCheckStoreError(PROJECT_CHECK_WRITE_FAILED) from None
        return _claim_remote_existing(
            config_dir,
            validated_project,
            validated_task,
            validated_head,
            validated_trust,
            validated_checks,
            existing,
        )
    return ProjectCheckClaim(CLAIM_RUN)


def save_project_remote_check_outcome(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    check_name: str,
    outcome: str,
    *,
    refusal: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> ProjectCheckRecord:
    """Save the next remote check outcome or refusal in declaration order."""
    validated_project, validated_task, validated_head, validated_trust = (
        _validated_record_keys(project, task, head, trust_digest)
    )
    validated_check = _validate_check_name(check_name)
    validated_outcome, validated_refusal = _validate_outcome(outcome, refusal)

    _config_dir, record, target = _load_for_update(
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
        env,
        home,
        PROJECT_REMOTE_CHECK_RECORD_FILENAME,
    )
    if record.decision is not None:
        raise ProjectCheckStoreError(PROJECT_CHECK_COMPLETE)
    if record.entries and record.entries[-1].outcome != OUTCOME_PASS:
        raise ProjectCheckStoreError(PROJECT_CHECK_ORDER_INVALID)
    index = len(record.entries)
    if index >= len(record.checks):
        raise ProjectCheckStoreError(PROJECT_CHECK_ORDER_INVALID)
    if record.checks[index] != validated_check:
        raise ProjectCheckStoreError(PROJECT_CHECK_ORDER_INVALID)

    entries = record.entries + (
        ProjectCheckEntry(
            check=validated_check,
            outcome=validated_outcome,
            refusal=validated_refusal,
        ),
    )
    updated = ProjectCheckRecord(
        project=record.project,
        task=record.task,
        head=record.head,
        trust_digest=record.trust_digest,
        checks=record.checks,
        entries=entries,
        decision=None,
    )
    _write_update(target, updated)
    return updated


def save_project_remote_check_result(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    check_name: str,
    result: object,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> ProjectCheckRecord:
    """Save the fixed outcome of one remote runner result in order."""
    validated_project, validated_task, validated_head, validated_trust = (
        _validated_record_keys(project, task, head, trust_digest)
    )
    validated_check = _validate_check_name(check_name)
    validated_outcome = remote_outcome_from_result(result)
    return save_project_remote_check_outcome(
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
        validated_check,
        validated_outcome,
        env=env,
        home=home,
    )


def save_project_remote_check_refusal(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    check_name: str,
    refusal_code: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> ProjectCheckRecord:
    """Save one remote check's fixed refusal code in declaration order."""
    validated_project, validated_task, validated_head, validated_trust = (
        _validated_record_keys(project, task, head, trust_digest)
    )
    validated_check = _validate_check_name(check_name)
    validated_outcome, validated_refusal = _validate_outcome(
        OUTCOME_REFUSED, refusal_code
    )
    return save_project_remote_check_outcome(
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
        validated_check,
        validated_outcome,
        refusal=validated_refusal,
        env=env,
        home=home,
    )


def save_project_remote_check_decision(
    project: str,
    task: str,
    head: str,
    trust_digest: str,
    decision: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Union[str, os.PathLike[str]]] = None,
) -> ProjectCheckRecord:
    """Save the overall remote decision after validating saved entries."""
    validated_project, validated_task, validated_head, validated_trust = (
        _validated_record_keys(project, task, head, trust_digest)
    )
    validated_decision = _validate_decision(decision)

    _config_dir, record, target = _load_for_update(
        validated_project,
        validated_task,
        validated_head,
        validated_trust,
        env,
        home,
        PROJECT_REMOTE_CHECK_RECORD_FILENAME,
    )
    if record.decision is not None:
        raise ProjectCheckStoreError(PROJECT_CHECK_COMPLETE)
    if not _entries_follow_checks(
        record.checks, record.entries, validated_decision
    ):
        raise ProjectCheckStoreError(PROJECT_CHECK_DECISION_INVALID)
    updated = ProjectCheckRecord(
        project=record.project,
        task=record.task,
        head=record.head,
        trust_digest=record.trust_digest,
        checks=record.checks,
        entries=record.entries,
        decision=validated_decision,
    )
    _write_update(target, updated)
    return updated


__all__ = [
    "CLAIM_BLOCK",
    "CLAIM_REUSE",
    "CLAIM_RUN",
    "DECISION_FAILED",
    "DECISION_NOT_FINISHED",
    "DECISION_PASSED",
    "DECISION_REFUSED",
    "DECISIONS",
    "MAX_OUTPUT_TEXT_BYTES",
    "MAX_RECORD_BYTES",
    "OUTCOME_FAIL",
    "OUTCOME_NOT_FINISHED",
    "OUTCOME_PASS",
    "OUTCOME_REFUSED",
    "OUTCOMES",
    "OUTPUT_JUDGED_BYTES",
    "PROJECT_CHECK_COMPLETE",
    "PROJECT_CHECK_CONFIG_DIR_INVALID",
    "PROJECT_CHECK_DECISION_INVALID",
    "PROJECT_CHECK_DIRECTORY_UNSAFE",
    "PROJECT_CHECK_FILE_UNSAFE",
    "PROJECT_CHECK_HEAD_INVALID",
    "PROJECT_CHECK_HOME_INVALID",
    "PROJECT_CHECK_MALFORMED",
    "PROJECT_CHECK_MISMATCHED",
    "PROJECT_CHECK_NAME_INVALID",
    "PROJECT_CHECK_NAMES_INVALID",
    "PROJECT_CHECK_NOT_CLAIMED",
    "PROJECT_CHECK_ORDER_INVALID",
    "PROJECT_CHECK_OUTCOME_INVALID",
    "PROJECT_CHECK_OUTPUT_FILENAME",
    "PROJECT_CHECK_OVERSIZED",
    "PROJECT_CHECK_PROJECT_INVALID",
    "PROJECT_CHECK_RECORDS_DIRNAME",
    "PROJECT_CHECK_RECORD_FILENAME",
    "PROJECT_CHECK_REFUSAL_INVALID",
    "PROJECT_CHECK_SYMLINK",
    "PROJECT_CHECK_TASK_INVALID",
    "PROJECT_CHECK_TRUST_INVALID",
    "PROJECT_CHECK_UNREADABLE",
    "PROJECT_CHECK_WRITE_FAILED",
    "PROJECT_REMOTE_CHECK_RECORD_FILENAME",
    "ProjectCheckClaim",
    "ProjectCheckEntry",
    "ProjectCheckOutput",
    "ProjectCheckRecord",
    "ProjectCheckStoreError",
    "claim_project_check_record",
    "claim_project_remote_check_record",
    "discard_project_check_output",
    "load_project_check_output",
    "load_project_check_record",
    "load_project_remote_check_record",
    "lock_project_check_record",
    "lock_project_remote_check_record",
    "outcome_from_result",
    "project_check_output_path",
    "project_check_record_path",
    "project_remote_check_record_path",
    "remote_outcome_from_result",
    "save_project_check_decision",
    "save_project_check_outcome",
    "save_project_check_output",
    "save_project_check_refusal",
    "save_project_check_result",
    "save_project_remote_check_decision",
    "save_project_remote_check_outcome",
    "save_project_remote_check_refusal",
    "save_project_remote_check_result",
]
