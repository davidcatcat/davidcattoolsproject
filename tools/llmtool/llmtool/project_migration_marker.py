"""In-memory validation and gate rules for the legacy migration marker.

Implements the ``legacy_migration`` marker rules from
``docs/design/a13-1-registration-trust-design.md`` (section 5.2, the marker
part of case N4, and case N30) without performing any file, Git, or network I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import re

from .trust import TrustError

_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
_MARKER_KEYS = frozenset({"project_id", "legacy_trust_sha256"})


@dataclass(frozen=True)
class LegacyMigrationMarker:
    """Validated ``legacy_migration`` marker from ``registry.json``."""

    project_id: str
    legacy_trust_sha256: str


def validate_migration_marker(
    marker: object,
    projects: Mapping[str, object],
) -> LegacyMigrationMarker | None:
    """Validate ``marker`` against ``projects`` and return it, or ``None``.

    Raises ``TrustError("PROJECT_REGISTRY_INVALID")`` when ``projects`` is not
    a mapping or ``marker`` is neither ``None`` nor a mapping with exact keys
    ``project_id`` (a ``str`` key present in ``projects``) and
    ``legacy_trust_sha256`` (64 lower-case hex characters).
    """
    if not isinstance(projects, Mapping):
        raise TrustError("PROJECT_REGISTRY_INVALID")
    if marker is None:
        return None
    if not isinstance(marker, Mapping) or set(marker.keys()) != _MARKER_KEYS:
        raise TrustError("PROJECT_REGISTRY_INVALID")

    project_id = marker["project_id"]
    digest = marker["legacy_trust_sha256"]
    if type(project_id) is not str or project_id not in projects:
        raise TrustError("PROJECT_REGISTRY_INVALID")
    if type(digest) is not str or _SHA256_HEX.fullmatch(digest) is None:
        raise TrustError("PROJECT_REGISTRY_INVALID")

    return LegacyMigrationMarker(
        project_id=project_id,
        legacy_trust_sha256=digest,
    )


def _require_unset_marker(
    marker: object,
    projects: Mapping[str, object],
) -> None:
    validated = validate_migration_marker(marker, projects)
    if validated is not None:
        raise TrustError("PROJECT_LEGACY_ALREADY_MIGRATED")


def require_migration_allowed(
    marker: object,
    projects: Mapping[str, object],
) -> None:
    """Refuse a migration request when ``marker`` is invalid or already set."""
    _require_unset_marker(marker, projects)


def require_legacy_entry_allowed(
    marker: object,
    projects: Mapping[str, object],
) -> None:
    """Refuse a legacy entry point when ``marker`` is invalid or already set."""
    _require_unset_marker(marker, projects)
