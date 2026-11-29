"""Gate for legacy llmtool entry points after A13.1 project migration.

Design: ``docs/design/a13-1-registration-trust-design.md`` sections 5.1,
5.2, 6.1 and 6.4 (cases N3 and N30).

The gate is a pure decision. The caller passes whether the registry file
exists, the already-parsed and shape-valid registry or ``None``, the
``legacy_migration`` marker, and the entry names under ``projects/``.
The gate performs no I/O, does not run the per-operation legacy separation
check, and does not import the marker module.
"""

from __future__ import annotations

PROJECT_REGISTRY_MISSING = "PROJECT_REGISTRY_MISSING"
PROJECT_LEGACY_ALREADY_MIGRATED = "PROJECT_LEGACY_ALREADY_MIGRATED"


class LegacyEntryGateError(Exception):
    """Sanitized legacy-entry refusal; ``code`` is the only detail."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def legacy_entry_allowed(
    *,
    registry_exists: bool,
    registry: object | None,
    migration_marker: object | None,
    project_entries: list[str],
) -> bool:
    """Return ``True`` when a legacy entry point may proceed.

    ``registry_exists`` says whether ``registry.json`` exists and
    ``registry`` is its parsed, shape-valid value, or ``None`` when absent.
    ``migration_marker`` is the registry's ``legacy_migration`` value;
    ``None`` means the legacy trust has not been migrated.
    ``project_entries`` lists the names under ``projects/``; an empty list
    means the directory is absent or empty.

    Raises:
        LegacyEntryGateError: ``PROJECT_REGISTRY_MISSING`` when the registry
            is absent while ``projects/`` has entries, or
            ``PROJECT_LEGACY_ALREADY_MIGRATED`` when a marker is set.
        ValueError: When the registry presence flag and the parsed registry
            disagree. Such a caller is not the shape-valid input this gate
            accepts, so the gate fails closed.
    """
    if migration_marker is not None:
        raise LegacyEntryGateError(PROJECT_LEGACY_ALREADY_MIGRATED)
    if not registry_exists:
        if registry is not None:
            raise ValueError("an absent registry must be None")
        if project_entries:
            raise LegacyEntryGateError(PROJECT_REGISTRY_MISSING)
        return True

    if registry is None:
        raise ValueError("a present registry must be parsed")
    return True
