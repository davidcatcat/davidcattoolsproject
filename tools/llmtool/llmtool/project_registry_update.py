"""Pure A13.1 project registry update transform.

Implements the pure registry document transition for project registration and
legacy migration (registration-trust design sections 2.2, 2.3 and 5.2; cases
N2, N3, N4 and N30) without performing any file, Git, ``gh`` or network I/O.
"""

from __future__ import annotations

import hashlib

from .project_key import (
    PROJECT_KEY_COLLISION,
    PROJECT_KEY_INVALID,
    PROJECT_REGISTRY_INVALID,
    ProjectKeyError,
    check_key,
    check_key_collision,
    check_registry,
)
from .project_migration_marker import (
    require_migration_allowed,
    validate_migration_marker,
)
from .trust import TrustError

PROJECT_REGISTRY_MISSING = "PROJECT_REGISTRY_MISSING"
PROJECT_LEGACY_ALREADY_MIGRATED = "PROJECT_LEGACY_ALREADY_MIGRATED"


class ProjectRegistryUpdateError(ValueError):
    """Sanitized registry-update refusal; ``code`` is the only detail."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _normalize_entry_names(entry_names: object) -> tuple[str, ...]:
    """Validate and materialize caller-supplied ``projects/`` entry names."""
    if isinstance(entry_names, (str, bytes, bytearray)):
        raise ProjectRegistryUpdateError(PROJECT_REGISTRY_INVALID)
    try:
        names = tuple(entry_names)  # type: ignore[arg-type]
    except TypeError:
        raise ProjectRegistryUpdateError(PROJECT_REGISTRY_INVALID) from None
    for name in names:
        if type(name) is not str:
            raise ProjectRegistryUpdateError(PROJECT_REGISTRY_INVALID)
    return names


def update_registry(
    document: dict[str, object] | None,
    project_key: object,
    trust_bytes: object,
    entry_names: object = (),
    legacy_trust_sha256: object = None,
) -> dict[str, object]:
    """Return a new registry document adding ``project_key`` for ``trust_bytes``.

    When ``document`` is ``None`` (registry absent), ``entry_names`` must be
    empty; otherwise :data:`PROJECT_REGISTRY_MISSING` is raised. Existing
    project records and any existing ``legacy_migration`` marker are copied
    unchanged. When ``legacy_trust_sha256`` is provided, the call represents
    legacy migration: an already-set marker refuses with
    :data:`PROJECT_LEGACY_ALREADY_MIGRATED`, and otherwise the marker is set in
    the returned document.
    """
    try:
        validated_key = check_key(project_key)
    except ProjectKeyError as exc:
        raise ProjectRegistryUpdateError(exc.code) from None

    if type(trust_bytes) is not bytes:
        raise ProjectRegistryUpdateError(PROJECT_REGISTRY_INVALID)

    normalized_entries = _normalize_entry_names(entry_names)

    if document is None:
        if normalized_entries:
            raise ProjectRegistryUpdateError(PROJECT_REGISTRY_MISSING)
        existing_projects: dict[str, dict[str, str]] = {}
        existing_marker = None
    else:
        try:
            check_registry(document)
        except ProjectKeyError as exc:
            raise ProjectRegistryUpdateError(exc.code) from None
        existing_projects = document["projects"]  # type: ignore[assignment]
        existing_marker = document["legacy_migration"]

    try:
        check_key_collision(
            validated_key,
            registered_keys=existing_projects.keys(),
            entry_names=normalized_entries,
            existing=False,
        )
    except ProjectKeyError as exc:
        raise ProjectRegistryUpdateError(exc.code) from None

    trust_sha256 = hashlib.sha256(trust_bytes).hexdigest()
    new_projects: dict[str, dict[str, str]] = {
        key: {"trust_sha256": entry["trust_sha256"]}
        for key, entry in existing_projects.items()
    }
    new_projects[validated_key] = {"trust_sha256": trust_sha256}

    if legacy_trust_sha256 is not None:
        try:
            require_migration_allowed(existing_marker, existing_projects)
            validate_migration_marker(
                {
                    "project_id": validated_key,
                    "legacy_trust_sha256": legacy_trust_sha256,
                },
                new_projects,
            )
        except TrustError as exc:
            raise ProjectRegistryUpdateError(exc.code) from None
        new_marker: dict[str, str] | None = {
            "project_id": validated_key,
            "legacy_trust_sha256": legacy_trust_sha256,  # type: ignore[dict-item]
        }
    else:
        new_marker = (
            None if existing_marker is None else dict(existing_marker)  # type: ignore[arg-type]
        )

    new_document: dict[str, object] = {
        "schema_version": 1,
        "projects": new_projects,
        "legacy_migration": new_marker,
    }
    try:
        check_registry(new_document)
    except ProjectKeyError as exc:
        raise ProjectRegistryUpdateError(exc.code) from None
    return new_document


__all__ = [
    "PROJECT_KEY_COLLISION",
    "PROJECT_KEY_INVALID",
    "PROJECT_LEGACY_ALREADY_MIGRATED",
    "PROJECT_REGISTRY_INVALID",
    "PROJECT_REGISTRY_MISSING",
    "ProjectRegistryUpdateError",
    "update_registry",
]
