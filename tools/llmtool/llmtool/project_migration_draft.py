"""Draft builder and digest check for legacy self-development migration.

Implements A13.1 section 5.3 steps 3, 4 and 7 without performing file I/O,
network queries, or registry writes.
"""

from __future__ import annotations

from collections.abc import Mapping
import hmac
from typing import Any

from llmtool.project_trust_schema import validate_project_trust
from llmtool.trust import TrustError

_LEGACY_COPY_KEYS = (
    "canonical_root",
    "workspace_root",
    "tasks_root",
    "repository",
    "ci_trust",
    "tools",
)


def _to_plain(value: Any) -> Any:
    """Recursively copy mappings and sequences, converting tuples to lists."""
    if isinstance(value, Mapping):
        return {key: _to_plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_to_plain(item) for item in value]
    return value


def build_migration_draft(
    legacy: Mapping[str, Any] | None = None,
    *,
    project_id: str | None = None,
    target_branch: str | None = None,
    github_identity: Mapping[str, Any] | None = None,
    permissions: Mapping[str, Any] | None = None,
    repository_identity: Mapping[str, Any] | None = None,
    root_identity: Mapping[str, Any] | None = None,
    checks: list[Any] | tuple[Any, ...] | None = None,
    uid: int | None = None,
    home: str | None = None,
) -> dict[str, Any]:
    """Build and schema-validate a project trust draft from legacy values and user inputs."""
    required_inputs = (
        legacy,
        project_id,
        target_branch,
        github_identity,
        permissions,
        repository_identity,
        root_identity,
        checks,
    )
    if any(value is None for value in required_inputs):
        raise TrustError("PROJECT_INPUT_REQUIRED")

    if not isinstance(legacy, Mapping):
        raise TrustError("TRUST_SCHEMA_INVALID")

    for key in _LEGACY_COPY_KEYS:
        if key not in legacy:
            raise TrustError("TRUST_SCHEMA_INVALID")

    draft: dict[str, Any] = {
        "schema_version": 1,
        "project_id": project_id,
        "repository_identity": _to_plain(repository_identity),
        "root_identity": _to_plain(root_identity),
        "target_branch": target_branch,
        "github_identity": _to_plain(github_identity),
        "permissions": _to_plain(permissions),
        "checks": _to_plain(checks),
    }
    for key in _LEGACY_COPY_KEYS:
        draft[key] = _to_plain(legacy[key])

    validate_project_trust(draft, uid=uid, home=home)
    return draft


def verify_legacy_digest_unchanged(
    loaded_sha256: str | None = None,
    commit_sha256: str | None = None,
) -> bool:
    """Compare the legacy bytes SHA-256 at load with the one at commit."""
    if (
        loaded_sha256 is None
        or commit_sha256 is None
        or type(loaded_sha256) is not str
        or type(commit_sha256) is not str
        or not loaded_sha256
        or not commit_sha256
    ):
        raise TrustError("PROJECT_INPUT_REQUIRED")
    if not hmac.compare_digest(loaded_sha256, commit_sha256):
        raise TrustError("TRUST_CHANGED_DURING_RUN")
    return True
