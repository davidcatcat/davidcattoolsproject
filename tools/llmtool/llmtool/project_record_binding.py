"""In-memory binding decision for project-scoped worktree and Task records.

Implements the A13.1 migration ruling (design sections 5.3 and 5.2, case
N34): a record that carries an explicit ``project_id`` belongs only to that
project; a record without one belongs to the migrated legacy project only
when the migration marker names the selected project and the record's
trust-binding digest equals the digest the marker recorded. Every other case
refuses ``PROJECT_RECORD_UNBOUND``.

The decision takes plain values and performs no file, Git, network or other
I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
import hmac
from typing import Any

from .project_migration_marker import LegacyMigrationMarker
from .trust import TrustError

PROJECT_RECORD_UNBOUND = "PROJECT_RECORD_UNBOUND"


def _digests_equal(left: object, right: object) -> bool:
    """Compare two digest strings without raising on malformed input."""
    if type(left) is not str or type(right) is not str:
        return False
    try:
        return hmac.compare_digest(left, right)
    except TypeError:
        return False


def record_is_bound(
    record: Any,
    *,
    selected_project_id: Any,
    migration_marker: LegacyMigrationMarker | None,
    record_trust_sha256: Any,
) -> bool:
    """Return ``True`` when ``record`` belongs to the selected project.

    ``record`` is a mapping that may carry an explicit ``project_id``.
    ``selected_project_id`` is the project key chosen for the operation.
    ``migration_marker`` is the validated ``legacy_migration`` value (or
    ``None`` when no migration is recorded). ``record_trust_sha256`` is the
    record's trust-binding digest.

    A record with an explicit ``project_id`` is bound only when the value is
    exactly the selected key. A record without one is bound only when the
    marker names the selected project and the record digest equals the
    ``legacy_trust_sha256`` recorded at migration. Anything else, including
    malformed input, raises ``TrustError("PROJECT_RECORD_UNBOUND")`` without
    including any input value in the error.
    """
    if not isinstance(record, Mapping):
        raise TrustError(PROJECT_RECORD_UNBOUND)
    if type(selected_project_id) is not str or not selected_project_id:
        raise TrustError(PROJECT_RECORD_UNBOUND)

    if "project_id" in record:
        project_id = record["project_id"]
        if type(project_id) is not str or project_id != selected_project_id:
            raise TrustError(PROJECT_RECORD_UNBOUND)
        return True

    if migration_marker is None:
        raise TrustError(PROJECT_RECORD_UNBOUND)
    marker_project_id = getattr(migration_marker, "project_id", None)
    marker_digest = getattr(migration_marker, "legacy_trust_sha256", None)
    if type(marker_project_id) is not str or marker_project_id != selected_project_id:
        raise TrustError(PROJECT_RECORD_UNBOUND)
    if not _digests_equal(record_trust_sha256, marker_digest):
        raise TrustError(PROJECT_RECORD_UNBOUND)
    return True
