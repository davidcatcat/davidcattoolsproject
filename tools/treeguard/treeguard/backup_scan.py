"""TreeGuard B1 backup path screening (Issue #2787).

Screens caller-supplied relative paths under a worktree root before backup
archiving:
1. File-type and root-containment screen (no symlink following at the final
   component, no file-content reads).
2. Credential-looking path screen using a fixed, documented rule set.
3. Combined backup scan applying explicit caller exclusions.

This module is self-contained (standard library only) and defines its own
result and exception types without importing other TreeGuard modules.
"""

from __future__ import annotations

from dataclasses import dataclass
import fnmatch
import os
from pathlib import Path
import stat
from typing import Iterable, Optional, Sequence, Tuple, Union


PathLikeStr = Union[str, os.PathLike]

# Stable upper-case refusal / screen reasons.
REASON_SYMLINK = "SYMLINK"
REASON_DEVICE = "DEVICE"
REASON_FIFO_OR_SOCKET = "FIFO_OR_SOCKET"
REASON_NON_REGULAR_FILE = "NON_REGULAR_FILE"
REASON_MISSING = "MISSING"
REASON_PATH_OUTSIDE_ROOT = "PATH_OUTSIDE_ROOT"
REASON_INVALID_PATH = "INVALID_PATH"
REASON_STAT_ERROR = "STAT_ERROR"
REASON_CREDENTIAL_PATH = "CREDENTIAL_PATH"
REASON_MULTIPLE_REFUSALS = "MULTIPLE_REFUSALS"


@dataclass(frozen=True)
class CredentialRule:
    """A single documented rule for identifying credential-looking paths."""

    code: str
    pattern: str
    description: str


# Fixed documented rule set for credential-looking paths (Issue #2787 B1).
# Matched case-insensitively against the final path component in any directory.
CREDENTIAL_PATH_RULES: Tuple[CredentialRule, ...] = (
    CredentialRule(
        code="DOTENV_EXACT",
        pattern=".env",
        description="Dotenv file (.env)",
    ),
    CredentialRule(
        code="DOTENV_PREFIX",
        pattern=".env.*",
        description="Environment-specific dotenv file (.env.*)",
    ),
    CredentialRule(
        code="PEM_SUFFIX",
        pattern="*.pem",
        description="PEM certificate or key file (*.pem)",
    ),
    CredentialRule(
        code="ID_PREFIX",
        pattern="id_*",
        description="SSH-style identity file (id_*, such as id_rsa and id_ed25519)",
    ),
    CredentialRule(
        code="KEY_SUFFIX",
        pattern="*.key",
        description="Private key file (*.key)",
    ),
    CredentialRule(
        code="P12_SUFFIX",
        pattern="*.p12",
        description="PKCS#12 credential archive (*.p12)",
    ),
    CredentialRule(
        code="PFX_SUFFIX",
        pattern="*.pfx",
        description="PKCS#12 credential archive (*.pfx)",
    ),
)


class BackupScanError(Exception):
    """Exception carrying a stable upper-case reason string."""

    def __init__(self, reason: str, message: str = "") -> None:
        self.reason = reason
        super().__init__(message or reason)


@dataclass(frozen=True)
class PathScreenResult:
    """Result of screening a single path for archive eligibility."""

    path: str
    archivable: bool
    reason: Optional[str] = None


@dataclass(frozen=True)
class PathRefusal:
    """A single refused path and its stable upper-case refusal reason."""

    path: str
    reason: str


@dataclass(frozen=True)
class BackupScanResult:
    """Combined result of file-type screening and credential-path screening."""

    ok: bool
    reason: Optional[str]
    archivable: Tuple[str, ...]
    excluded: Tuple[str, ...]
    refused: Tuple[PathRefusal, ...]


def _normalize_rel_str(rel_path: PathLikeStr) -> str:
    """Convert a path-like object to a normalized native-separator string."""
    raw = os.fspath(rel_path)
    seps = (os.sep, os.altsep) if os.altsep else (os.sep,)
    prefixes = tuple(f".{sep}" for sep in seps)
    while raw.startswith(prefixes):
        for prefix in prefixes:
            if raw.startswith(prefix):
                raw = raw[len(prefix) :]
                break
    sep_chars = "".join(seps)
    if raw not in ("", *seps):
        raw = raw.rstrip(sep_chars)
    return raw


def _is_within_root(root_real: str, candidate_real: str) -> bool:
    """Return True if candidate_real is root_real or a descendant of it."""
    try:
        return os.path.commonpath([root_real, candidate_real]) == root_real
    except ValueError:
        return False


def _screen_single_path(root_real: str, rel_path: PathLikeStr) -> PathScreenResult:
    """Screen one relative path under an already-resolved root directory."""
    raw_str = os.fspath(rel_path)
    if not raw_str or "\x00" in raw_str:
        return PathScreenResult(
            path=raw_str, archivable=False, reason=REASON_INVALID_PATH
        )

    native_path = Path(raw_str)
    if native_path.is_absolute() or bool(native_path.drive) or bool(native_path.root):
        return PathScreenResult(
            path=raw_str, archivable=False, reason=REASON_PATH_OUTSIDE_ROOT
        )

    parts = native_path.parts
    if ".." in parts:
        return PathScreenResult(
            path=raw_str, archivable=False, reason=REASON_PATH_OUTSIDE_ROOT
        )

    if not parts or parts == (".",):
        return PathScreenResult(
            path=raw_str, archivable=False, reason=REASON_NON_REGULAR_FILE
        )

    parent_parts = parts[:-1]
    leaf = parts[-1]
    if parent_parts:
        parent_joined = os.path.join(root_real, *parent_parts)
        try:
            parent_real = os.path.realpath(parent_joined)
        except ValueError:
            return PathScreenResult(
                path=raw_str, archivable=False, reason=REASON_INVALID_PATH
            )
        except OSError:
            return PathScreenResult(
                path=raw_str, archivable=False, reason=REASON_STAT_ERROR
            )
        if not _is_within_root(root_real, parent_real):
            return PathScreenResult(
                path=raw_str, archivable=False, reason=REASON_PATH_OUTSIDE_ROOT
            )
    else:
        parent_real = root_real

    target = os.path.join(parent_real, leaf)
    try:
        st = os.lstat(target)
    except (FileNotFoundError, NotADirectoryError):
        return PathScreenResult(path=raw_str, archivable=False, reason=REASON_MISSING)
    except ValueError:
        return PathScreenResult(
            path=raw_str, archivable=False, reason=REASON_INVALID_PATH
        )
    except OSError:
        return PathScreenResult(path=raw_str, archivable=False, reason=REASON_STAT_ERROR)

    mode = st.st_mode
    if stat.S_ISLNK(mode):
        return PathScreenResult(path=raw_str, archivable=False, reason=REASON_SYMLINK)
    if stat.S_ISBLK(mode) or stat.S_ISCHR(mode):
        return PathScreenResult(path=raw_str, archivable=False, reason=REASON_DEVICE)
    if stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode):
        return PathScreenResult(
            path=raw_str, archivable=False, reason=REASON_FIFO_OR_SOCKET
        )
    if not stat.S_ISREG(mode):
        return PathScreenResult(
            path=raw_str, archivable=False, reason=REASON_NON_REGULAR_FILE
        )

    return PathScreenResult(path=raw_str, archivable=True, reason=None)


def screen_archive_paths(
    root: PathLikeStr, rel_paths: Sequence[PathLikeStr]
) -> Tuple[PathScreenResult, ...]:
    """Screen relative paths under root for archive eligibility.

    Never follows a symbolic link at the last component and never reads file
    contents. Distinguishes symbolic links, devices, FIFOs/sockets, other
    non-regular files, missing paths, and paths that leave the root.
    """
    root_real = os.path.realpath(os.fspath(root))
    return tuple(_screen_single_path(root_real, p) for p in rel_paths)


def match_credential_rule(rel_path: PathLikeStr) -> Optional[CredentialRule]:
    """Return the matching CredentialRule for rel_path, or None."""
    normalized = _normalize_rel_str(rel_path)
    if not normalized or "\x00" in normalized or normalized in (".", os.sep, os.altsep):
        return None
    basename = Path(normalized).name
    if not basename or basename in (".", ".."):
        return None
    basename_lower = basename.lower()
    for rule in CREDENTIAL_PATH_RULES:
        if fnmatch.fnmatchcase(basename_lower, rule.pattern.lower()):
            return rule
    return None


def is_credential_path(rel_path: PathLikeStr) -> bool:
    """Return True if rel_path looks like a credential in any directory."""
    return match_credential_rule(rel_path) is not None


def scan_backup_paths(
    root: PathLikeStr,
    rel_paths: Sequence[PathLikeStr],
    exclusions: Optional[Iterable[PathLikeStr]] = None,
) -> BackupScanResult:
    """Combine file-type and credential-path screening with explicit exclusions.

    Any path refused by the file-type screen or any credential-looking path not
    present in exclusions causes a refusal with a stable upper-case reason.
    Explicitly excluded credential-looking paths are omitted from archivable
    and reported in excluded.
    """
    exclusion_set = {_normalize_rel_str(item) for item in (exclusions or ())}
    screen_results = screen_archive_paths(root, rel_paths)

    archivable = []
    excluded = []
    refused = []

    for item in screen_results:
        if not item.archivable:
            refused.append(
                PathRefusal(
                    path=item.path,
                    reason=item.reason or REASON_STAT_ERROR,
                )
            )
            continue

        normalized = _normalize_rel_str(item.path)
        if is_credential_path(item.path):
            if normalized in exclusion_set:
                excluded.append(item.path)
            else:
                refused.append(
                    PathRefusal(path=item.path, reason=REASON_CREDENTIAL_PATH)
                )
            continue

        if normalized in exclusion_set:
            excluded.append(item.path)
            continue

        archivable.append(item.path)

    if not refused:
        return BackupScanResult(
            ok=True,
            reason=None,
            archivable=tuple(archivable),
            excluded=tuple(excluded),
            refused=(),
        )

    distinct_reasons = {r.reason for r in refused}
    top_reason = (
        next(iter(distinct_reasons))
        if len(distinct_reasons) == 1
        else REASON_MULTIPLE_REFUSALS
    )
    return BackupScanResult(
        ok=False,
        reason=top_reason,
        archivable=tuple(archivable),
        excluded=tuple(excluded),
        refused=tuple(refused),
    )
