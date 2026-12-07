"""Read-only comparison of recorded vs. observed worktree identity facts."""

from __future__ import annotations

from dataclasses import dataclass

_MISSING = object()


class VerifyError(ValueError):
    """Refusal raised when worktree identity facts or inputs are invalid."""

    def __init__(self, reason: str, detail: str = "") -> None:
        if not isinstance(reason, str) or not reason or reason != reason.upper():
            raise ValueError("VerifyError reason must be a non-empty upper-case string")
        self.reason = reason
        message = f"{reason}: {detail}" if detail else reason
        super().__init__(message)


def _require_non_empty_str(value: object, field_name: str, missing_reason: str, invalid_reason: str) -> str:
    if value is _MISSING or value is None:
        raise VerifyError(missing_reason, f"{field_name} is required")
    if not isinstance(value, str) or not value.strip():
        raise VerifyError(invalid_reason, f"{field_name} must be a non-empty string")
    return value


def _require_non_negative_int(value: object, field_name: str, missing_reason: str, invalid_reason: str) -> int:
    if value is _MISSING or value is None:
        raise VerifyError(missing_reason, f"{field_name} is required")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise VerifyError(invalid_reason, f"{field_name} must be a non-negative integer")
    return value


def _require_bool(value: object, field_name: str, missing_reason: str, invalid_reason: str) -> bool:
    if value is _MISSING or value is None:
        raise VerifyError(missing_reason, f"{field_name} is required")
    if not isinstance(value, bool):
        raise VerifyError(invalid_reason, f"{field_name} must be a bool")
    return value


@dataclass(frozen=True)
class WorktreeIdentityFacts:
    """Immutable set of R3 identity facts for a registered worktree."""

    real_path: str
    device_id: int
    inode: int
    owner_uid: int
    mode: int
    branch_name: str
    head_commit: str
    lock_present: bool
    record_digest: str

    def __init__(
        self,
        *args: object,
        real_path: object = _MISSING,
        device_id: object = _MISSING,
        inode: object = _MISSING,
        owner_uid: object = _MISSING,
        mode: object = _MISSING,
        branch_name: object = _MISSING,
        head_commit: object = _MISSING,
        lock_present: object = _MISSING,
        record_digest: object = _MISSING,
        **kwargs: object,
    ) -> None:
        if args:
            raise VerifyError(
                "UNEXPECTED_POSITIONAL_ARGS",
                f"positional arguments are not supported ({len(args)} given)",
            )
        if kwargs:
            unexpected = ", ".join(sorted(kwargs))
            raise VerifyError(
                "UNEXPECTED_KEYWORD_ARGS",
                f"unexpected keyword argument(s): {unexpected}",
            )
        object.__setattr__(
            self,
            "real_path",
            _require_non_empty_str(real_path, "real_path", "MISSING_REAL_PATH", "INVALID_REAL_PATH"),
        )
        object.__setattr__(
            self,
            "device_id",
            _require_non_negative_int(device_id, "device_id", "MISSING_DEVICE_ID", "INVALID_DEVICE_ID"),
        )
        object.__setattr__(
            self,
            "inode",
            _require_non_negative_int(inode, "inode", "MISSING_INODE", "INVALID_INODE"),
        )
        object.__setattr__(
            self,
            "owner_uid",
            _require_non_negative_int(owner_uid, "owner_uid", "MISSING_OWNER_UID", "INVALID_OWNER_UID"),
        )
        object.__setattr__(
            self,
            "mode",
            _require_non_negative_int(mode, "mode", "MISSING_MODE", "INVALID_MODE"),
        )
        object.__setattr__(
            self,
            "branch_name",
            _require_non_empty_str(branch_name, "branch_name", "MISSING_BRANCH_NAME", "INVALID_BRANCH_NAME"),
        )
        object.__setattr__(
            self,
            "head_commit",
            _require_non_empty_str(head_commit, "head_commit", "MISSING_HEAD_COMMIT", "INVALID_HEAD_COMMIT"),
        )
        object.__setattr__(
            self,
            "lock_present",
            _require_bool(lock_present, "lock_present", "MISSING_LOCK_PRESENT", "INVALID_LOCK_PRESENT"),
        )
        object.__setattr__(
            self,
            "record_digest",
            _require_non_empty_str(record_digest, "record_digest", "MISSING_RECORD_DIGEST", "INVALID_RECORD_DIGEST"),
        )


@dataclass(frozen=True)
class IdentityMismatch:
    """Single fact mismatch between recorded and observed worktree identity."""

    fact: str
    reason: str
    recorded: object
    observed: object


@dataclass(frozen=True)
class VerifyResult:
    """Outcome of comparing recorded and observed worktree identity facts."""

    verified: bool
    mismatches: tuple[IdentityMismatch, ...]


_FACT_MISMATCH_REASONS: tuple[tuple[str, str], ...] = (
    ("real_path", "REAL_PATH_CHANGED"),
    ("device_id", "DEVICE_CHANGED"),
    ("inode", "INODE_CHANGED"),
    ("owner_uid", "OWNER_CHANGED"),
    ("mode", "MODE_CHANGED"),
    ("branch_name", "BRANCH_CHANGED"),
    ("head_commit", "HEAD_MISMATCH"),
    ("record_digest", "RECORD_CHANGED"),
)


def verify_worktree_identity(
    recorded: WorktreeIdentityFacts,
    observed: WorktreeIdentityFacts,
) -> VerifyResult:
    """Compare recorded and observed worktree identity facts without side effects."""
    if not isinstance(recorded, WorktreeIdentityFacts):
        raise VerifyError("INVALID_RECORDED_FACTS", "recorded must be WorktreeIdentityFacts")
    if not isinstance(observed, WorktreeIdentityFacts):
        raise VerifyError("INVALID_OBSERVED_FACTS", "observed must be WorktreeIdentityFacts")

    mismatches: list[IdentityMismatch] = []
    for fact_name, reason in _FACT_MISMATCH_REASONS:
        rec_val = getattr(recorded, fact_name)
        obs_val = getattr(observed, fact_name)
        if rec_val != obs_val:
            mismatches.append(
                IdentityMismatch(
                    fact=fact_name,
                    reason=reason,
                    recorded=rec_val,
                    observed=obs_val,
                )
            )

    if recorded.lock_present != observed.lock_present:
        lock_reason = "LOCK_MISSING" if recorded.lock_present else "LOCK_UNEXPECTED"
        mismatches.append(
            IdentityMismatch(
                fact="lock_present",
                reason=lock_reason,
                recorded=recorded.lock_present,
                observed=observed.lock_present,
            )
        )

    return VerifyResult(verified=not mismatches, mismatches=tuple(mismatches))
